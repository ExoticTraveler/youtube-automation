from argparse import Namespace
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import broll_match as matcher

CLI = Path(__file__).resolve().parents[1] / "broll-match"


class MockEmbeddings:
    identity = {"backend": "synthetic", "revision": 1}
    images = 0

    def __init__(self, model_dir=None, device=None):
        pass

    def embed_image(self, path):
        assert path.read_bytes().startswith(b"\xff\xd8")
        MockEmbeddings.images += 1
        return [1, 0]

    def embed_text(self, text):
        return [0, 1] if "unrelated" in text else [1, 0]


class Matching(unittest.TestCase):
    def test_rank_intervals_and_duplicate_suppression(self):
        def clip(name, data):
            return {"source": name, "duration": 30,
                    "frames": [{"time": t, "vector": matcher.normal(v)} for t, v in data]}

        first = clip("first.mp4", [(0, [1, 0]), (5, [1, 0]), (10, [0, 1]), (15, [1, 0])])
        second = clip("second.mp4", [(5, [1, 0.1])])
        segments = [{"segment": i, "text": "synthetic", "narration_start": None,
                     "narration_end": None} for i in (1, 2, 3)]
        picks = matcher.rank(segments, [first, second], MockEmbeddings(), 5, 0.25, 1)
        self.assertEqual([(r["source"], r["start"], r["end"]) for r in picks],
                         [("first.mp4", 0, 7.5), ("first.mp4", 12.5, 17.5),
                          ("second.mp4", 2.5, 7.5)])
        many = matcher.rank(segments[:1], [first, second], MockEmbeddings(), 5, 0.25, 5)
        self.assertEqual([r["rank"] for r in many], [1, 2, 3])

    def test_weak_and_missing(self):
        segment = [{"segment": 1, "text": "unrelated"}]
        clip = {"source": "clip.mp4", "duration": 2, "frames": [{"time": 0, "vector": [1, 0]}]}
        weak, = matcher.rank(segment, [clip], MockEmbeddings(), 5, 0.25, 5)
        self.assertEqual((weak["status"], weak["similarity"], weak["end"]), ("weak", 0, 2))
        missing, = matcher.rank(segment, [], None, 5, 0.25, 5)
        self.assertEqual((missing["status"], missing["source"]), ("missing", None))


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "Synthetic project"
        self.folder = self.root / "Nested Area" / "B-roll" / "Camera A"
        self.folder.mkdir(parents=True)
        self.narration = self.root / "Narration draft.md"
        self.narration.write_text("# Synthetic title\n\nA **red** scene.\n\n"
                                  "An [unrelated](https://example.invalid) scene.\n")
        self.output = self.root / ".broll-match"
        self.video = self.folder / "red scene.mov"
        self.args = Namespace(project=self.root, narration=self.narration, dry_run=False,
                              model_dir=self.root / "No local model", device="cpu",
                              interval=5, threshold=0.25, top_k=5)
        MockEmbeddings.images = 0

    def synthesize(self):
        self.assertIsNotNone(shutil.which("ffmpeg"), "install ffmpeg for deterministic tests")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y",
                        "-f", "lavfi", "-i", "color=red:s=128x96:r=4:d=11",
                        "-c:v", "mpeg4", str(self.video)], check=True)

    def match(self):
        return matcher.run(self.args, backend=MockEmbeddings)

    def manifest(self):
        return json.loads((self.output / "manifest.json").read_text())

    def test_narration_markdown_text_and_srt(self):
        segments = matcher.ingest(self.narration)
        self.assertEqual([r["text"] for r in segments], ["A red scene.", "An unrelated scene."])
        self.assertIsNone(segments[0]["narration_start"])
        txt = self.root / "plain.txt"
        txt.write_text("A wrapped line\nwith text.\n\nAnother paragraph.")
        self.assertEqual([r["text"] for r in matcher.ingest(txt)],
                         ["A wrapped line with text.", "Another paragraph."])
        srt = self.root / "actual.srt"
        srt.write_text("1\n00:00:01,234 --> 00:00:05,006\n<i>First</i> line\n\n"
                       "2\n00:00:05,007 --> 00:00:11,712\nSecond line\n")
        first, second = matcher.ingest(srt)
        self.assertEqual((first["narration_start"], first["narration_end"]),
                         ("00:00:01,234", "00:00:05,006"))
        self.assertEqual(second["narration_end"], "00:00:11,712")
        self.assertEqual(first["text"], "First line")

    def test_nested_discovery_and_read_only_cli(self):
        self.video.touch()
        ignored = self.root / "Outside.mov"
        ignored.touch()
        (self.root / "Linked B-roll").symlink_to(self.folder)
        (self.folder / "Linked.mov").symlink_to(ignored)
        before = {str(p): p.lstat().st_mtime_ns for p in self.root.rglob("*")}
        self.assertEqual(matcher.discover(self.root), [self.video])
        proc = subprocess.run([str(CLI), str(self.root), "--narration", str(self.narration),
                               "--dry-run"], check=True, capture_output=True, text=True)
        self.assertIn("2 narration segments, 1 video", proc.stdout)
        self.assertEqual(before, {str(p): p.lstat().st_mtime_ns for p in self.root.rglob("*")})
        self.assertFalse(self.output.exists())

    def test_ffmpeg_cache_reports_and_invalidation(self):
        self.synthesize()
        original = self.video.read_bytes()
        with (patch.dict(os.environ, {"https_proxy": "http://127.0.0.1:1",
                                      "http_proxy": "http://127.0.0.1:1"}),
              patch("socket.getaddrinfo", side_effect=AssertionError("DNS lookup")),
              patch("socket.create_connection", side_effect=AssertionError("network connection"))):
            self.assertEqual(self.match(), 0)
            self.assertEqual(self.match(), 0)
        record, = self.manifest()["videos"]
        self.assertEqual(record["frame_times"], [0, 5, 10])
        self.assertEqual(record["duration"], 11)
        self.assertEqual(record["cache"], "hit")
        self.assertEqual(MockEmbeddings.images, 3)
        self.assertEqual(self.video.read_bytes(), original)
        for name in ("guide.md", "matches.csv", "matches.json", "manifest.json"):
            self.assertTrue((self.output / name).is_file())
        matches = json.loads((self.output / "matches.json").read_text())
        self.assertEqual([row["status"] for row in matches], ["matched", "weak"])
        self.assertEqual(matches[0]["source"], "Nested Area/B-roll/Camera A/red scene.mov")
        self.args.interval = 4
        self.assertEqual(self.match(), 0)
        self.assertEqual(self.manifest()["videos"][0]["frame_times"], [0, 4, 8])
        self.assertEqual(self.manifest()["videos"][0]["cache"], "miss")
        with patch.object(MockEmbeddings, "identity", {"backend": "synthetic", "revision": 2}):
            self.assertEqual(self.match(), 0)
            self.assertEqual(self.manifest()["videos"][0]["cache"], "miss")
        current = self.video.stat()
        os.utime(self.video, ns=(current.st_atime_ns, current.st_mtime_ns + 1_000_000_000))
        self.assertEqual(self.match(), 0)
        self.assertEqual(self.manifest()["videos"][0]["cache"], "miss")

    def test_corrupt_and_missing_video_reports(self):
        self.assertEqual(self.match(), 0)
        self.assertIn("missing", (self.output / "matches.csv").read_text())
        self.video.write_bytes(b"not a video")
        self.assertEqual(self.match(), 1)
        error, = self.manifest()["errors"]
        self.assertEqual(error["source"], self.video.relative_to(self.root).as_posix())
        self.assertIn("missing", (self.output / "matches.csv").read_text())

    def test_missing_weights_fail_clearly(self):
        with self.assertRaisesRegex(ValueError, "CLIP weights missing"):
            matcher.LocalClip(self.args.model_dir, "cpu")
