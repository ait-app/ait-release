import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import coverage_measurement as coverage


class CoverageMeasurementTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ait = Path(temp.name).resolve() / "Ait workspace"
        self.ait.mkdir()

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.ait, text=True).strip()

        git("init", "-q", "-b", "test")
        (self.ait / ".gitignore").write_text(".tmp/\n")
        git("add", ".gitignore")
        git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "fixture")
        self.source = git("rev-parse", "HEAD")
        self.calls = []
        self.real_run = subprocess.run

    def fake_cargo(self, args, **kwargs):
        if args[0] != "cargo":
            return self.real_run(args, **kwargs)
        self.assertEqual(kwargs["cwd"], self.ait)
        self.calls.append(args)
        kwargs["stdout"].write("test result: ok\n")
        totals = {key: {"covered": 2, "count": 3} for key in ("regions", "functions", "lines")}
        report = Path(args[args.index("--output-path") + 1])
        report.write_text(json.dumps({"data": [{"totals": totals, "files": [{"filename": "src/lib.rs"}]}]}))
        return subprocess.CompletedProcess(args, 0)

    def test_measures_both_scopes_in_ignored_target_directory(self):
        with patch.object(subprocess, "run", side_effect=self.fake_cargo):
            output = coverage.measure(self.ait, "v0.2.0", self.source)
        self.assertEqual(output.parent, self.ait / ".tmp")
        self.assertEqual(len(self.calls), 2)
        for args in self.calls:
            self.assertEqual(args[:3], ["cargo", "llvm-cov", "--locked"])
            self.assertNotIn("--workspace", args)
        self.assertNotIn("provider-claude", self.calls[0])
        self.assertIn("provider-claude", self.calls[1])
        summary = (output / "coverage-rust.md").read_text()
        self.assertIn(self.source, summary)
        self.assertEqual(summary.count("lines 2/3 (66.67%)"), 2)
        for scope in ("A", "B"):
            self.assertIn("test result: ok", (output / f"coverage-rust-{scope}.log").read_text())
        self.assertFalse((output / "coverage-evidence.md").exists())

    def test_wrong_or_dirty_checkout_never_runs_cargo(self):
        with patch.object(subprocess, "run", side_effect=self.fake_cargo):
            with self.assertRaisesRegex(ValueError, "HEAD"):
                coverage.measure(self.ait, "v0.2.0", "b" * 40)
            (self.ait / "user change").touch()
            with self.assertRaisesRegex(ValueError, "干净"):
                coverage.measure(self.ait, "v0.2.0", self.source)
        self.assertFalse(self.calls)
        self.assertFalse((self.ait / ".tmp").exists())

    def test_failed_measurement_preserves_diagnostics_without_publishing_a_summary(self):
        def fail_second(args, **kwargs):
            result = self.fake_cargo(args, **kwargs)
            if args[0] == "cargo" and len(self.calls) == 2:
                result.returncode = 1
            return result

        with patch.object(subprocess, "run", side_effect=fail_second), self.assertRaisesRegex(ValueError, "口径 B"):
            coverage.measure(self.ait, "v0.2.0", self.source)
        output, = (self.ait / ".tmp").iterdir()
        self.assertTrue((output / "coverage-rust-B.log").exists())
        self.assertFalse((output / "coverage-rust.md").exists())
