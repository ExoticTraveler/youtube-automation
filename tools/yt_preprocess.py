"""Offline orchestration for project-local preprocessing jobs."""
import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile

from . import vad_batch as vad

KINDS = {"nar": "nar", "int": "int", "broll": "broll", "b-roll": "broll",
         "b roll": "broll", "b_roll": "broll"}
GOOD = {"complete", "unchanged"}


def discover(project, config, selected):
    found = set()
    jobs = []
    for base, dirs, files in os.walk(project, followlinks=False):
        folder = Path(base)
        dirs[:] = sorted(name for name in dirs if not name.startswith(".")
                         and not name.lower().endswith(".fcpxmld")
                         and not (folder / name).is_symlink())
        kind = KINDS.get(folder.name.casefold()) if folder != project else None
        if kind not in selected:
            continue
        found.add(kind)
        if kind == "broll" or config.get(kind, {}).get("adapter") == "command":
            jobs.append((kind, folder))
            dirs[:] = []
            continue
        for name in dirs[:]:
            match = vad.UNIT.fullmatch(name)
            if match:
                dirs.remove(name)
                unit = folder / name
                if match.group(1).casefold() != kind:
                    jobs.append((kind, unit))
                elif any(p.suffix.lower() in vad.MEDIA for p in unit.iterdir()):
                    jobs.append((kind, unit))
    return jobs, selected - found


def read_json(path, default):
    if path.is_symlink():
        raise ValueError(f"symlink refused: {path}")
    if not path.exists():
        return default
    if not path.is_file():
        raise ValueError(f"expected a regular file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_config(project):
    config = read_json(project / "yt-preprocess.json", {})
    if not isinstance(config, dict) or config.keys() - {"nar", "int", "broll"}:
        raise ValueError("configuration must map nar, int or broll to adapters")
    for kind, adapter in config.items():
        if not isinstance(adapter, dict):
            raise ValueError(f"invalid adapter for {kind}")
        if adapter.get("adapter") == "vad" and kind != "broll":
            for key in ("editor", "work_root"):
                if not isinstance(adapter.get(key), str) or not Path(adapter[key]).is_absolute():
                    raise ValueError(f"{kind}: VAD requires absolute {key}")
            work = Path(adapter["work_root"]).resolve()
            if vad.within(work, project) or vad.within(project, work):
                raise ValueError(f"{kind}: VAD work_root must be separate from the project")
        elif adapter.get("adapter") == "command":
            for key, required in (("argv", {"{input}", "{output}"}),
                                  ("validate", {"{output}"})):
                argv = adapter.get(key)
                if (not isinstance(argv, list) or not argv
                        or any(not isinstance(arg, str) or not arg for arg in argv)
                        or not required.issubset(argv)
                        or not Path(argv[0]).is_absolute()):
                    raise ValueError(f"{kind}: invalid {key} argument vector")
        else:
            raise ValueError(f"{kind}: unsupported adapter")
    return config


def save_manifest(state, records):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state,
                                     prefix=".manifest-", delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump({"schema": 1, "jobs": records}, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temp, state / "manifest.json")
        finally:
            temp.unlink(missing_ok=True)


def tree_signature(path):
    return vad.signature(sorted(vad.snapshot(path)))


def invoke(argv, source, output, descriptor):
    values = {"{input}": str(source), "{output}": str(output)}
    return subprocess.run([values.get(arg, arg) for arg in argv], check=False,
                          pass_fds=(descriptor,)).returncode


def inspect(project, state, kind, source, adapter, previous):
    record = {"status": "pending", "input_signature": tree_signature(source)}
    if previous.get("input_signature") not in (None, record["input_signature"]):
        record["reason"] = "inputs changed"
    is_command = adapter and adapter["adapter"] == "command"
    if is_command:
        if previous.get("status") in GOOD and "reason" not in record:
            try:
                output = project / previous["output"]
                if output.resolve() != output or not vad.within(output, state / "runs"):
                    raise ValueError("invalid recorded output path")
                if (previous["adapter_signature"] == vad.signature(adapter)
                        and vad.signature(vad.output_snapshot(output)) == previous["output_signature"]):
                    return dict(previous, status="unchanged")
            except (OSError, ValueError, KeyError):
                pass
            record["reason"] = "output or adapter changed"
        elif previous.get("status") in {"running", "interrupted"}:
            record.setdefault("reason", "previous attempt interrupted")
        return record

    if len(source.relative_to(project).parts) < 3:
        raise ValueError("VAD requires at least CITY/KIND/UNIT beneath PROJECT_DIR")
    output = vad.output_for(source)
    vad.validate_output_target(source.parents[2], source, output)
    record["output"] = str(output.relative_to(project))
    stage = vad.stage_dir(output)
    if vad.valid_existing(source, output):
        record["status"] = "unchanged"
    elif any(path.exists() or path.is_symlink() for path in (output, vad.manifest_path(output))):
        detail = "VAD output or manifest requires inspection"
        if "reason" in record:
            detail = f"{record['reason']}. {detail}"
        record.update(status="blocked", reason=detail)
    elif stage.exists() or stage.is_symlink():
        if (adapter and previous.get("status") in {"running", "interrupted"}
                and stage_identity(stage) == previous.get("vad_stage")
                and previous.get("vad_stage") is not None):
            record.update(reason="previous attempt interrupted", vad_stage=previous["vad_stage"])
        else:
            record.update(status="blocked", reason="VAD staging requires inspection")
    elif not adapter:
        record.update(status="unconfigured", reason=f"configure a local {kind} adapter")
    return record


def stage_identity(stage):
    if stage.is_symlink() or not stage.is_dir():
        return None
    info = stage.stat()
    return [info.st_dev, info.st_ino]


def execute(project, state, source, adapter, record, descriptor, checkpoint):
    if adapter["adapter"] == "vad":
        editor = Path(adapter["editor"])
        work_root = Path(adapter["work_root"]).resolve()
        if not editor.is_file() or not work_root.is_dir():
            raise ValueError("VAD editor and work_root must already exist")
        output = vad.output_for(source)
        stage = vad.stage_dir(output)
        if "vad_stage" in record:
            if stage_identity(stage) != record["vad_stage"]:
                raise ValueError("VAD staging changed during recovery")
            archive = Path(tempfile.mkdtemp(prefix=f"{stage.name}.recovered-", dir=stage.parent))
            stage.rename(archive / "staging")
            record.pop("vad_stage")

        def remember_stage(claimed_stage):
            record["vad_stage"] = stage_identity(claimed_stage)
            checkpoint()

        result = vad.process_one(source, output, editor, source.parents[2], work_root,
                                 pass_fds=(descriptor,), on_stage=remember_stage)
        record.pop("vad_stage", None)
        if result not in {"CREATED", "SKIP_VERIFIED"} or not vad.valid_existing(source, output):
            raise ValueError(result)
        return dict(record, status="complete", input_signature=tree_signature(source))

    runs = state / "runs"
    if runs.is_symlink():
        raise ValueError("symlinked runs directory")
    runs.mkdir(exist_ok=True)
    attempt = Path(tempfile.mkdtemp(prefix="job-", dir=runs))
    output = attempt / "output"
    code = invoke(adapter["argv"], source, output, descriptor)
    if code:
        raise ValueError(f"processor exited {code}")
    vad.output_snapshot(output)
    code = invoke(adapter["validate"], source, output, descriptor)
    if code:
        raise ValueError(f"validator exited {code}")
    if tree_signature(source) != record["input_signature"]:
        raise ValueError("inputs changed during processing")
    return dict(record, status="complete", output=str(output.relative_to(project)),
                output_signature=vad.signature(vad.output_snapshot(output)),
                adapter_signature=vad.signature(adapter))


def run(args):
    project = args.project.resolve(strict=True)
    if not project.is_dir():
        raise ValueError("project must be a directory")
    state = project / ".yt-preprocess"
    if state.is_symlink():
        raise ValueError("symlinked state directory")
    read_only = args.dry_run or args.status
    config = load_config(project)
    with ExitStack() as stack:
        descriptor = None
        if not read_only:
            state.mkdir(exist_ok=True)
            descriptor = os.open(state / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            stack.callback(os.close, descriptor)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("project is already processing") from None
        saved = read_json(state / "manifest.json", {"schema": 1, "jobs": {}})
        if saved.get("schema") != 1 or not isinstance(saved.get("jobs"), dict):
            raise ValueError("unsupported project manifest")
        records = saved["jobs"]
        jobs, missing = discover(project, config, set(args.only))
        for kind in sorted(missing):
            print(f"missing       {kind}")
        failed = False
        for kind, source in jobs:
            relative = str(source.relative_to(project))
            key = f"{kind}:{relative}"
            adapter = config.get(kind)
            previous = records.get(key, {})
            record = {}
            try:
                if kind == "broll" and not adapter:
                    record = {"status": "unconfigured", "reason": "configure an existing B-roll processor"}
                else:
                    record = inspect(project, state, kind, source, adapter, previous)
                if not read_only and record["status"] == "pending":
                    def checkpoint():
                        records[key] = dict(record, status="running")
                        save_manifest(state, records)

                    checkpoint()
                    record = execute(project, state, source, adapter, record, descriptor,
                                     checkpoint)
            except KeyboardInterrupt:
                if not read_only:
                    records[key] = dict(record, status="interrupted")
                    save_manifest(state, records)
                raise
            except (OSError, ValueError, TypeError) as error:
                record.update(status="failed", reason=str(error))
            if not read_only:
                records[key] = record
                save_manifest(state, records)
            detail = record.get("reason", "")
            if args.status and previous and previous.get("status") != record["status"]:
                detail += f" [last run: {previous.get('status')}]"
            print(f"{record['status']:<13} {kind} {relative} {detail}".rstrip(), flush=True)
            failed |= record["status"] not in GOOD | {"pending"}
        if not read_only and not jobs:
            save_manifest(state, records)
        return int(failed and not read_only)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--status", action="store_true")
    parser.add_argument("--only", default="nar,int,broll")
    args = parser.parse_args(argv)
    args.only = args.only.split(",")
    if set(args.only) - {"nar", "int", "broll"}:
        parser.error("--only accepts a comma-separated selection of nar,int,broll")
    try:
        return run(args)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, TypeError, AttributeError) as error:
        parser.exit(2, f"yt-preprocess: {error}\n")
