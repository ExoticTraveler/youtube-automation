"""Recommend local B-roll intervals for narration without rendering media."""
import argparse
from contextlib import contextmanager
import csv
import fcntl
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from .broll_embeddings import LocalClip
from .final_subtitle_autogen import narration_paragraphs, parse_srt

VIDEO = {".mp4", ".mov", ".mxf", ".mkv", ".m4v", ".avi", ".webm", ".mts", ".m2ts"}
BROLL = {"broll", "b-roll", "b roll", "b_roll"}
FIELDS = ("segment", "text", "narration_start", "narration_end", "rank", "source",
          "start", "end", "similarity", "status")


def ingest(path):
    text = path.read_text(encoding="utf-8-sig")
    suffix = path.suffix.lower()
    if suffix == ".srt":
        cues = parse_srt(text)
        segments = [(html.unescape(re.sub(r"<[^>]+>", "", cue["text"])),
                     *cue["timing"].split()[:3:2]) for cue in cues]
    elif suffix in {".md", ".markdown", ".txt"}:
        paragraphs = (narration_paragraphs(text) if suffix != ".txt"
                      else re.split(r"\n\s*\n", text))
        segments = []
        for paragraph in paragraphs:
            sentences = re.split(r"(?<=[.!?])\s+", " ".join(paragraph.split()))
            chunk = []
            for sentence in sentences:
                for word in sentence.split():
                    chunk.append(word)
                    if len(chunk) >= 36:
                        segments.append((" ".join(chunk), None, None))
                        chunk = []
                if len(chunk) >= 20:
                    segments.append((" ".join(chunk), None, None))
                    chunk = []
            if chunk:
                segments.append((" ".join(chunk), None, None))
    else:
        raise ValueError("narration must be Markdown, plain text (.txt), or SRT")
    result = [{"segment": i, "text": " ".join(line.split()),
               "narration_start": start, "narration_end": end}
              for i, (line, start, end) in enumerate(segments, 1) if line.strip()]
    if not result:
        raise ValueError("no narration segments found")
    return result


def discover(project):
    videos = []
    for base, dirs, files in os.walk(project, followlinks=False, onerror=raise_walk_error):
        folder = Path(base)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (folder / d).is_symlink())
        if not any(part.casefold() in BROLL for part in folder.relative_to(project).parts):
            continue
        videos.extend(folder / name for name in sorted(files)
                      if Path(name).suffix.lower() in VIDEO
                      and not (folder / name).is_symlink() and (folder / name).is_file())
    return videos


def raise_walk_error(exc):
    raise exc


def tool(argv):
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    if result.returncode:
        lines = [line for line in result.stderr.splitlines() if line.strip()]
        raise ValueError(lines[-1] if lines else f"{argv[0]} exited {result.returncode}")
    return result


@contextmanager
def extract(video, interval, ffmpeg, ffprobe):
    """Yield duration and on-disk frames with stream-relative presentation times."""
    probe = json.loads(tool([ffprobe, "-v", "error", "-protocol_whitelist", "file",
                             "-select_streams", "v:0", "-show_entries",
                             "stream=duration:format=duration", "-of", "json",
                             str(video)]).stdout)
    if not probe.get("streams"):
        raise ValueError("no video stream")
    value = probe["streams"][0].get("duration")
    if value in (None, "N/A"):
        value = probe.get("format", {}).get("duration", "nan")
    duration = float(value)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("video duration unavailable")
    with tempfile.TemporaryDirectory(prefix="broll-frames-") as folder:
        filters = (f"setpts=PTS-STARTPTS,select=isnan(prev_selected_t)+"
                   f"gte(t-prev_selected_t\\,{interval}),"
                   "scale=384:384:force_original_aspect_ratio=decrease,showinfo")
        result = tool([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "info",
                       "-protocol_whitelist", "file", "-threads", "1", "-i", str(video),
                       "-map", "0:v:0", "-an", "-sn", "-dn", "-filter_threads", "1",
                       "-vf", filters, "-fps_mode", "vfr", "-q:v", "3", "-threads", "1",
                       str(Path(folder) / "%09d.jpg")])
        times = [float(value) for value in re.findall(r"\bpts_time:([0-9.eE+-]+)", result.stderr)]
        frames = sorted(Path(folder).glob("*.jpg"))
        if not frames or len(times) != len(frames) or any(
                not math.isfinite(t) or not 0 <= t < duration for t in times):
            raise ValueError("FFmpeg returned missing or inconsistent frame timestamps")
        yield duration, list(zip(times, frames))


def normal(vector):
    values = [float(value) for value in vector]
    length = math.hypot(*values)
    if not length or not math.isfinite(length):
        raise ValueError("embedding is empty, zero or nonfinite")
    return [value / length for value in values]


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def source_identity(path):
    with path.open("rb") as media:
        info = os.fstat(media.fileno())
        digest = hashlib.sha256(media.read(65536))
        media.seek(max(0, info.st_size - 65536))
        digest.update(media.read(65536))
        after = os.fstat(media.fileno())
    identity = (info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev)
    if identity != (after.st_size, after.st_mtime_ns, after.st_ino, after.st_dev):
        raise ValueError("source changed while reading")
    return [*identity, digest.hexdigest()]


@contextmanager
def atomic_text(path):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="",
                                     dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            yield handle
            handle.flush()
            handle.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def write_json(path, value):
    with atomic_text(path) as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")


def index(project, paths, cache, model, interval, ffmpeg, ffprobe):
    settings = {"interval_seconds": interval, "extractor": "ffmpeg-select-384-v1",
                "ffmpeg": tool([ffmpeg, "-version"]).stdout.splitlines()[0],
                "ffprobe": tool([ffprobe, "-version"]).stdout.splitlines()[0],
                "model": model.identity}
    clips, errors = [], []
    for path in paths:
        name = path.relative_to(project).as_posix()
        entry = cache / (signature(name) + ".json")
        try:
            identity = source_identity(path)
            key = signature([identity, settings])
            previous = None
            if entry.is_file() and not entry.is_symlink():
                try:
                    previous = json.loads(entry.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
            if (isinstance(previous, dict) and previous.get("key") == key
                    and previous.get("source") == name):
                try:
                    duration = float(previous["duration"])
                    frames = [{"time": float(f["time"]), "vector": normal(f["vector"])}
                              for f in previous["frames"]]
                    if (math.isfinite(duration) and frames
                            and all(0 <= f["time"] < duration for f in frames)
                            and all(a["time"] < b["time"] for a, b in zip(frames, frames[1:]))
                            and len({len(f["vector"]) for f in frames}) == 1):
                        clips.append(dict(previous, cache="hit", duration=duration, frames=frames))
                        continue
                except (KeyError, ValueError, TypeError):
                    pass
            with extract(path, interval, ffmpeg, ffprobe) as (duration, samples):
                frames = [{"time": timestamp, "vector": normal(model.embed_image(image))}
                          for timestamp, image in samples]
            if source_identity(path) != identity:
                raise ValueError("source changed during indexing")
            item = {"source": name, "duration": duration, "key": key, "frames": frames}
            write_json(entry, item)
            clips.append(dict(item, cache="miss"))
        except (OSError, ValueError) as exc:
            errors.append({"source": name, "error": str(exc)})
    return clips, errors, settings


def candidate_groups(times, scores, duration, interval, threshold):
    groups = []
    for i, score in enumerate(scores):
        if score < threshold:
            continue
        if groups and times[i] - times[groups[-1][-1]] <= interval * 1.5:
            groups[-1].append(i)
        else:
            groups.append([i])
    if not groups:
        groups = [[max(range(len(scores)), key=scores.__getitem__)]]
    return [{"start": round(max(0, times[group[0]] - interval / 2), 6),
             "end": round(min(duration, times[group[-1]] + interval / 2), 6),
             "similarity": max(scores[i] for i in group),
             "status": "matched" if scores[group[0]] >= threshold else "weak"}
            for group in groups]


def overlap(a, b):
    return (a["source"] == b["source"]
            and max(a["start"], b["start"]) < min(a["end"], b["end"]))


def rank(segments, clips, model, interval, threshold, top_k):
    rows, chosen = [], []
    for segment in segments:
        options = []
        if clips:
            query = normal(model.embed_text(segment["text"]))
            for clip in clips:
                times = [frame["time"] for frame in clip["frames"]]
                scores = [max(-1, min(1, math.fsum(a * b for a, b in
                          zip(query, frame["vector"], strict=True)))) for frame in clip["frames"]]
                options.extend(dict(item, source=clip["source"]) for item in
                               candidate_groups(times, scores, clip["duration"], interval, threshold))
        strong = [item for item in options if item["status"] == "matched"]
        # Prefer fresh intervals if similar, while keeping relevant fallback footage available.
        options = strong or options
        options.sort(key=lambda item: (
            -(item["similarity"] - (0.10 if any(overlap(item, old) for old in chosen) else 0)),
            -item["similarity"], item["source"], item["start"]))
        picks = []
        for option in options:
            if not any(overlap(option, previous) for previous in picks):
                picks.append(option)
                if len(picks) >= (top_k if strong else 1):
                    break
        if not picks:
            rows.append(dict(segment, rank=None, source=None, start=None, end=None,
                             similarity=None, status="missing"))
        for i, item in enumerate(picks, 1):
            rows.append(dict(segment, **item, rank=i))
        if strong and picks:
            chosen.append(picks[0])
    return rows


def markdown_cell(value):
    return html.escape(str(value), quote=False).replace("|", "&#124;").replace(
        "\n", " ").replace("`", "&#96;")


def report(directory, rows, manifest):
    write_json(directory / "matches.json", rows)
    with atomic_text(directory / "matches.csv") as handle:
        writer = csv.DictWriter(handle, FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    with atomic_text(directory / "guide.md") as handle:
        handle.write("# B-roll recommendations\n\nCosine similarity is a ranking score. "
                     "Review the source intervals in your editor.\n\n"
                     "| Segment | Narration | Cue | Rank | Source | Start (s) | End (s) | Similarity | Status |\n"
                     "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")
        for row in rows:
            cue = (f"{row['narration_start']} → {row['narration_end']}"
                   if row["narration_start"] else "")
            fields = [row["segment"], row["text"], cue, row["rank"], row["source"],
                      row["start"], row["end"],
                      f"{row['similarity']:.4f}" if row["similarity"] is not None else None,
                      row["status"]]
            handle.write("| " + " | ".join(markdown_cell(v) if v is not None else ""
                                           for v in fields) + " |\n")
        if manifest["errors"]:
            handle.write("\nSome videos could not be indexed. See manifest.json for diagnostics.\n")
    write_json(directory / "manifest.json", manifest)


def run(args, backend=LocalClip):
    project = args.project.resolve(strict=True)
    if not project.is_dir():
        raise ValueError("project must be a directory")
    segments = ingest(args.narration)
    videos = discover(project)
    if args.dry_run:
        print(f"{len(segments)} narration segments, {len(videos)} video files. "
              f"Sampling every {args.interval:g} seconds.")
        return 0
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ValueError("FFmpeg and ffprobe must be installed and on PATH")
    directory = project / ".broll-match"
    cache = directory / "cache"
    if directory.is_symlink() or cache.is_symlink():
        raise ValueError("symlinked output or cache directory")
    directory.mkdir(exist_ok=True)
    descriptor = os.open(directory / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("matcher already running for this project") from exc
        cache.mkdir(exist_ok=True)
        started = time.perf_counter()
        model = backend(args.model_dir, args.device) if videos else None
        loaded = time.perf_counter()
        clips, errors, settings = (index(project, videos, cache, model, args.interval,
                                         ffmpeg, ffprobe) if videos else ([], [], {}))
        indexed = time.perf_counter()
        rows = rank(segments, clips, model, args.interval, args.threshold, args.top_k)
        manifest = {
            "schema": 1, "settings": settings, "top_k": args.top_k, "threshold": args.threshold,
            "segments": len(segments), "errors": errors,
            "videos": [{"source": c["source"], "duration": c["duration"],
                        "cache": c["cache"], "frame_times": [f["time"] for f in c["frames"]]}
                       for c in clips],
            "seconds": {"model_load": loaded - started, "index": indexed - loaded,
                        "match": time.perf_counter() - indexed},
        }
        report(directory, rows, manifest)
        print(f"{directory}: {len(segments)} segments, {len(clips)} indexed videos, "
              f"{len(errors)} video errors")
        return int(bool(errors))
    finally:
        os.close(descriptor)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--narration", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--threshold", type=float, default=0.20)
    parser.add_argument("--model-dir", type=Path,
                        default=Path.home() / ".local/share/broll-match/clip-vit-base-patch32")
    parser.add_argument("--device", choices=("cpu", "mps"), default="cpu")
    args = parser.parse_args(argv)
    if (args.top_k < 1 or not math.isfinite(args.interval) or args.interval <= 0
            or not -1 <= args.threshold <= 1):
        parser.error("use positive --top-k and --interval, and --threshold between -1 and 1")
    try:
        return run(args)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(2, f"broll-match: {exc}\n")
