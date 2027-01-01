import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tools.yt_preprocess import main, vad


CLI = Path(__file__).resolve().parents[1] / "yt-preprocess"
PROCESS = """
from pathlib import Path
import sys
source, output = map(Path, sys.argv[1:])
output.write_bytes((source / 'source clip.mov').read_bytes() + b':processed')
"""
VALIDATE = """
from pathlib import Path
import sys
sys.exit(not Path(sys.argv[1]).read_bytes().endswith(b':processed'))
"""


class Preprocessing(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "A project"
        self.folder = self.root / "nested" / "another layer" / "B-roll"
        self.folder.mkdir(parents=True)
        self.source = self.folder / "source clip.mov"
        self.source.write_bytes(b"synthetic")
        self.config = self.root / "yt-preprocess.json"
        self.state = self.root / ".yt-preprocess"
        self.adapter = {
            "adapter": "command",
            "argv": [sys.executable, "-c", PROCESS, "{input}", "{output}"],
            "validate": [sys.executable, "-c", VALIDATE, "{output}"],
        }
        self.configure()

    def configure(self):
        self.config.write_text(json.dumps({"broll": self.adapter}))

    def cli(self, *flags, code=0):
        result = subprocess.run([str(CLI), str(self.root), *flags],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def record(self):
        jobs = json.loads((self.state / "manifest.json").read_text())["jobs"]
        return jobs["broll:nested/another layer/B-roll"]

    def test_discovery_missing_and_read_only_modes(self):
        before = sorted(self.root.rglob("*"))
        dry = self.cli("--dry-run")
        self.assertIn("pending", dry)
        self.assertIn("missing       int", dry)
        self.assertIn("missing       nar", dry)
        self.assertIn("B-roll", dry)
        self.assertNotIn("B-roll", self.cli("--status", "--only", "nar,int"))
        self.assertEqual(before, sorted(self.root.rglob("*")))

    def test_success_and_verified_skip_with_spaces(self):
        self.cli("--only", "broll")
        output = self.root / self.record()["output"]
        self.assertEqual(output.read_bytes(), b"synthetic:processed")
        manifest = (self.state / "manifest.json").read_bytes()
        self.assertIn("unchanged", self.cli("--status"))
        self.assertEqual(manifest, (self.state / "manifest.json").read_bytes())
        self.assertIn("unchanged", self.cli())
        self.assertEqual(output, self.root / self.record()["output"])
        self.assertEqual(self.source.read_bytes(), b"synthetic")

    def test_changed_input_preserves_old_output(self):
        self.cli()
        old = self.root / self.record()["output"]
        self.source.write_bytes(b"changed")
        self.assertIn("inputs changed", self.cli())
        self.assertEqual(old.read_bytes(), b"synthetic:processed")
        self.assertEqual((self.root / self.record()["output"]).read_bytes(), b"changed:processed")

    def test_corruption_triggers_rebuild(self):
        self.cli()
        old = self.root / self.record()["output"]
        old.write_bytes(b"corrupt")
        self.assertIn("output or adapter changed", self.cli())
        self.assertEqual(old.read_bytes(), b"corrupt")

    def test_subprocess_failure_and_retry(self):
        original = self.adapter["argv"].copy()
        self.adapter["argv"][2] = "raise SystemExit(7)"
        self.configure()
        self.assertIn("processor exited 7", self.cli(code=1))
        self.assertEqual(self.record()["status"], "failed")
        self.adapter["argv"] = original
        self.configure()
        self.assertIn("complete", self.cli())

    def test_validator_failure(self):
        self.adapter["validate"][2] = "raise SystemExit(3)"
        self.configure()
        self.assertIn("validator exited 3", self.cli(code=1))
        self.assertNotIn("output", self.record())

    def test_interrupted_job_resumes(self):
        with patch("tools.yt_preprocess.invoke", side_effect=KeyboardInterrupt):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(self.root)]), 130)
        self.assertEqual(self.record()["status"], "interrupted")
        self.assertIn("previous attempt interrupted", self.cli())
        self.assertEqual(self.record()["status"], "complete")

    def test_lock_rejects_second_execution_but_allows_status(self):
        self.state.mkdir()
        with (self.state / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertIn("already processing", self.cli(code=2))
            self.assertIn("pending", self.cli("--status"))
            self.assertFalse((self.state / "manifest.json").exists())

    def test_native_vad_delegation_and_protection(self):
        city = self.root / "nested" / "Country" / "City"
        work = Path(self.temp.name) / "reports"
        work.mkdir()
        editor = work / "mock editor.py"
        editor.write_text(
            "import sys\nfrom pathlib import Path\n"
            "output = Path(sys.argv[sys.argv.index('--output') + 1])\n"
            "output.mkdir()\n(output / 'Info.fcpxml').write_text('<fcpxml/>')\n")
        self.config.write_text(json.dumps({
            kind: {"adapter": "vad", "editor": str(editor), "work_root": str(work)}
            for kind in ("int", "nar")
        }))
        for kind in ("INT", "NAR"):
            unit = city / kind / f"{kind}-1"
            unit.mkdir(parents=True)
            clip = unit / "fixture.mov"
            clip.write_bytes(b"synthetic")
            os.utime(clip, (time.time() - 180,) * 2)
        int_stage = vad.stage_dir(vad.output_for(city / "INT" / "INT-1"))

        def interrupt(*args, **kwargs):
            (int_stage / "partial.txt").write_text("preserve this")
            raise KeyboardInterrupt

        with patch("tools.vad_batch.subprocess.run", side_effect=interrupt):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(self.root), "--only", "int"]), 130)
        self.assertTrue(int_stage.is_dir())
        self.assertIn("pending", self.cli("--dry-run", "--only", "int"))
        self.assertTrue(int_stage.is_dir())
        self.assertEqual(self.cli("--only", "nar,int").count("complete"), 2)
        archives = list(int_stage.parent.glob(int_stage.name + ".recovered-*/staging/partial.txt"))
        self.assertEqual([path.read_text() for path in archives], ["preserve this"])
        self.assertEqual(self.cli("--only", "nar,int").count("unchanged"), 2)
        clip.write_bytes(b"changed")
        self.assertIn("blocked", self.cli("--only", "nar", code=1))
        self.assertTrue(vad.output_for(unit).is_dir())
        self.assertEqual(clip.read_bytes(), b"changed")

    def test_unconfigured_broll(self):
        self.config.unlink()
        self.assertIn("unconfigured", self.cli(code=1))
