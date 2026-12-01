"""Check the public component build path and failed workspace ownership."""

import json
import os
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, regression_binary
from tools.build_application import application


class ApplicationHandoffTests(unittest.TestCase):
    def command(self, name, directory=None, *, env=None):
        arguments = [sys.executable, ROOT / "tools/build_application.py", name,
                     "--mizume", regression_binary()]
        if directory is not None:
            arguments.extend(["--directory", directory])
        return run(arguments, cwd=directory.parent if directory is not None else ROOT,
                   env=env, capture_output=True, text=True, timeout=40)

    def test_public_build_matches_the_existing_component_path(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for index, name in enumerate(("parquet-footer", "wav-wrap")):
                with self.subTest(name=name):
                    work = root / f"build {index}"
                    outcome = self.command(name, work)
                    self.assertEqual(outcome.returncode, 0, outcome)
                    observed = json.loads(outcome.stdout)

                    manual = root / f"manual {index}"
                    manual.mkdir()
                    expected = publish_component(regression_binary(), manual / "manual.spg.json",
                                                 application(name))
                    self.assertEqual(observed["sha256"], expected["artifact"]["sha256"])
                    self.assertEqual(observed["verified_requirements"], len(expected["verified_requirements"]))
                    self.assertTrue(Path(observed["executable"]).is_file())
                    self.assertTrue(Path(observed["graph"]).is_file())

    def test_refuses_existing_paths_and_cleans_failed_temporary_directory(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            occupied = root / "occupied"
            occupied.mkdir()
            original = occupied / "keep"
            original.write_text("known contents")
            dangling = root / "dangling"
            missing = root / "missing"
            dangling.symlink_to(missing)
            for destination in (occupied, dangling):
                outcome = self.command("parquet-footer", destination)
                self.assertNotEqual(outcome.returncode, 0, outcome)
            self.assertTrue(dangling.is_symlink())
            self.assertFalse(missing.exists())
            self.assertEqual(original.read_text(), "known contents")

            failed = root / "unpublished"
            temporary = root / "temporary"
            temporary.mkdir()
            environment = {**os.environ, "MIZUME_NATIVE_ARCHIVES": str(missing),
                           "TMPDIR": str(temporary)}
            outcome = self.command("release-diff", failed, env=environment)
            self.assertNotEqual(outcome.returncode, 0, outcome)
            self.assertIn("archive", outcome.stderr)
            self.assertFalse((failed / "release-diff").exists())
            self.assertTrue((failed / "diff.component.json").is_file())
            outcome = self.command("release-diff", env=environment)
            self.assertNotEqual(outcome.returncode, 0, outcome)
            self.assertIn("archive", outcome.stderr)
            self.assertEqual(list(temporary.iterdir()), [])
