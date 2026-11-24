import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from api_migration import ROOT, write_project
from migration_replay import archive, restore, source_directory
from migration_trials import sources


class SourceArchiveTests(unittest.TestCase):
    def test_integrity_before_restoration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / "project"
            project.mkdir()
            files = {"rates/mod.rs": b"some source\n", "solution.rs": b""}
            key = archive(root, files)
            self.assertEqual(archive(root, dict(reversed(list(files.items())))), key)
            restore(root, key, project)
            self.assertEqual(sources(project, "rust"), files)
            for name in ("solution.rs", "../escape"):
                with zipfile.ZipFile(root / (key + ".zip"), "w") as saved:
                    saved.writestr(name, b"changed")
                out = root / "empty"
                out.mkdir(exist_ok=True)
                with self.assertRaises(ValueError):
                    restore(root, key, out)
                self.assertFalse(any(out.iterdir()))
                self.assertFalse((root / "escape").exists())
            (project / "link.rs").symlink_to(root / (key + ".zip"))
            with self.assertRaises(ValueError):
                sources(project, "rust")

    def test_regrades_archived_submissions_of_all_three_arms(self):
        binary = ROOT / "target/release/coctra"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = root / "report.jsonl"
            directory = source_directory(report)
            directory.mkdir()
            lines = [{"config": {"callers": 2, "unrelated": 0}}]
            for arm in ("coctra", "rust", "cpp"):
                project = root / arm
                project.mkdir()
                write_project(arm, project, binary, 2, 0, "exception")
                lines.append({"arm": arm, "phase":"exception", "repetition":1,
                              "output_sha256": archive(directory, sources(project, arm))})
            report.write_text("".join(json.dumps(line) + "\n" for line in lines))
            output = subprocess.check_output([sys.executable, ROOT / "benchmarks/migration_replay.py", report], text=True)
            rows = list(map(json.loads, output.splitlines()))
            self.assertEqual([row["status"] for row in rows[1:]], ["passed"] * 3)
            for row in rows[1:]:
                self.assertEqual(row["checks"], {"ordinary":[True]*5, "substituted":[True]*5})
