"""Check the public component build path and failed workspace ownership."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import errno
import json
import os
from pathlib import Path
from subprocess import run
import sys
from tarfile import open as open_tar
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.native import portable_file_clis
from benchmarks.support import ROOT, git, regression_binary
from tools import package_preview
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

    def test_package_requires_the_complete_tagged_source_archive(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            tracked = ("README.md", "runner.sh")
            for name in (*tracked, "extra"):
                (root / name).write_text(name + "\n")
            (root / tracked[1]).chmod(0o755)
            git(root, "init", "--quiet")
            git(root, "add", *tracked)
            git(root, "commit", "--quiet", "-m", "Package candidate")
            commit = git(root, "rev-parse", "HEAD").stdout.strip()
            canonical = root / "canonical.tar"
            git(root, "archive", "--format=tar", "-o", str(canonical), commit)
            payload = root / "payload"
            payload.mkdir()
            target = "macos-arm64"
            artifacts = {"mizume": "verified compiler"}

            with (patch.object(portable_file_clis, "ROOT", root),
                  patch.object(package_preview, "ROOT", root),
                  patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})):
                expected = package_preview.source_archive_digest(commit)
                for label, names in (
                    ("complete", tracked),
                    ("missing", tracked[:1]),
                    ("extra", (*tracked, "extra")),
                ):
                    with self.subTest(label=label):
                        candidate = canonical
                        if label != "complete":
                            candidate = root / f"{label}.tar"
                            with open_tar(candidate, "w:", pax_headers={"comment": commit}) as archive:
                                for name in names:
                                    archive.add(root / name, arcname=name)
                        observed_commit, observed_digest = portable_file_clis.verified_source(candidate)
                        self.assertEqual(observed_commit, commit)
                        receipt = dict(source_commit=observed_commit, source_archive_sha256=observed_digest,
                                       target=package_preview.TARGETS[target]["receipt"], required_unverified=[],
                                       binary_sha256=artifacts["mizume"])
                        (payload / "components.json").write_text(json.dumps(receipt))
                        if label == "complete":
                            self.assertEqual(package_preview.checked_executables(
                                payload, target, commit, expected, {}), artifacts)
                        else:
                            with self.assertRaisesRegex(ValueError, "did not use the tagged source archive"):
                                package_preview.checked_executables(payload, target, commit, expected, {})

    def test_preview_collects_and_checks_every_archive(self):
        triple = package_preview.TARGETS["macos-arm64"]["triple"]

        def component(*pins):
            nodes = {str(i): dict(kind="native_archive", targets={triple: pin})
                     for i, pin in enumerate(pins)}
            return json.dumps(dict(nodes=nodes)).encode()

        gzip = "a" * 64
        vector = "b" * 64
        components = {"png": component(gzip), "mvt": component(gzip, vector), "gtfs-pathway-audit": component()}
        self.assertEqual(package_preview.approved_archives(components, "macos-arm64"), [gzip, vector])
        components["gtfs-pathway-audit"] = component(gzip)
        with self.assertRaisesRegex(ValueError, "Unexpected native archives declared for gtfs-pathway-audit"):
            package_preview.approved_archives(components, "macos-arm64")
        components["gtfs-pathway-audit"] = component()
        components["mvt"] = component(gzip, "invalid")
        with self.assertRaisesRegex(ValueError, "native archive pin for mvt"):
            package_preview.approved_archives(components, "macos-arm64")
        components["mvt"] = component()
        with self.assertRaisesRegex(ValueError, "No native archives declared for mvt"):
            package_preview.approved_archives(components, "macos-arm64")

    def test_preview_publishes_complete_set_and_allows_retry_at_same_path(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            candidate = root / "candidate"
            candidate.mkdir()
            (candidate / "Cargo.toml").write_text('[package]\nname = "mizume"\nversion = "0.1.0"\n')
            (candidate / "LICENSE").write_text("test only")
            (candidate / "examples").mkdir()
            for example in package_preview.EXAMPLES:
                (candidate / "examples" / example).write_bytes(b"test")
            targets = package_preview.TARGETS
            archives = {target: target.encode() + b" fixed archive" for target in targets}
            pins = {spec["triple"]: sha256(archives[target]).hexdigest() for target, spec in targets.items()}
            component = json.dumps({"nodes": {"1": {"kind": "native_archive", "targets": pins}}}).encode()
            (candidate / "demo.json").write_bytes(component)
            git(candidate, "init", "--quiet")
            git(candidate, "add", ".")
            git(candidate, "commit", "--quiet", "-m", "Complete test candidate")
            commit = git(candidate, "rev-parse", "HEAD").stdout.strip()

            with (patch.object(package_preview, "ROOT", candidate),
                  patch.object(package_preview, "APPLICATIONS", {"demo": "demo.json"}),
                  patch.object(package_preview, "notices")):
                source = package_preview.source_archive_digest(commit)
                payloads = {}
                for target, spec in targets.items():
                    payload = payloads[target] = root / target
                    payload.mkdir()
                    for name in ("mizume", "demo", "README.md"):
                        (payload / name).write_text(name)
                    receipt = {
                        "source_commit": commit, "source_archive_sha256": source, "target": spec["receipt"],
                        "required_unverified": [], "binary_sha256": sha256(b"mizume").hexdigest(),
                        "apps": {"demo": {"verified": 1, "source_sha256": sha256(component).hexdigest(),
                                          "executable_sha256": sha256(b"demo").hexdigest()}},
                    }
                    (payload / "components.json").write_text(json.dumps(receipt))
                    if target == "macos-arm64":
                        (payload / (pins[spec["triple"]] + ".a")).write_bytes(archives[target])

                output = root / "nested" / "candidate"
                with self.assertRaises(FileNotFoundError):
                    package_preview.assemble(commit, output, payloads)
                self.assertEqual(list(output.parent.iterdir()), [])
                missing = payloads["linux-arm64"] / (pins[targets["linux-arm64"]["triple"]] + ".a")
                missing.write_bytes(b"incorrect archive")
                with self.assertRaisesRegex(ValueError, "does not match the tagged approval"):
                    package_preview.assemble(commit, output, payloads)
                self.assertEqual(list(output.parent.iterdir()), [])
                missing.write_bytes(archives["linux-arm64"])

                occupied = output.parent / "empty"
                occupied.mkdir()
                link = output.parent / "dangling"
                link.symlink_to(output.parent / "nonexistent")
                for reserved in (occupied, link):
                    with self.assertRaises(FileExistsError):
                        package_preview.assemble(commit, reserved, payloads)
                self.assertTrue(occupied.is_dir())
                self.assertTrue(link.is_symlink())

                ready = Barrier(2, timeout=10)
                rename = Path.rename

                def race(path, target):
                    if target == output:
                        ready.wait()
                    return rename(path, target)

                with patch.object(Path, "rename", race), ThreadPoolExecutor(max_workers=2) as pool:
                    jobs = [pool.submit(package_preview.assemble, commit, output, payloads) for _ in range(2)]
                    failures = [job.exception(timeout=20) for job in jobs]
                self.assertEqual(sum(error is None for error in failures), 1)
                error, = [error for error in failures if error is not None]
                self.assertIsInstance(error, OSError)
                self.assertIn(error.errno, (errno.ENOTEMPTY, errno.EEXIST))
                self.assertEqual({entry.name for entry in output.parent.iterdir()},
                                 {output.name, occupied.name, link.name})
                manifest = dict((name, digest) for digest, name in (
                    line.split() for line in (output / "SHA256SUMS").read_text().splitlines()))
                self.assertEqual(set(manifest),
                                 {"mizume-0.1.0-source.tar.gz", "mizume-0.1.0-macos-arm64.tar.gz",
                                  "mizume-0.1.0-linux-arm64.tar.gz"})
                for name, digest in manifest.items():
                    self.assertEqual(sha256((output / name).read_bytes()).hexdigest(), digest)

    def test_exports_only_required_apps_and_retains_no_partial_directory(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            workspace = root / "workspace"
            apps = {}
            for name in ("first", "second", "other"):
                program = workspace / name / name
                program.parent.mkdir(parents=True)
                program.write_bytes(name.encode())
                program.chmod(0o755)
                apps[name] = {"executable_sha256": sha256(name.encode()).hexdigest()}

            destination = root / "apps"
            required = {"first", "second"}
            portable_file_clis.export_verified_apps(workspace, destination, apps, required)
            self.assertEqual({path.name for path in destination.iterdir()}, required)
            for name in required:
                self.assertEqual((destination / name).read_bytes(), name.encode())
                self.assertTrue((destination / name).stat().st_mode & 0o100)
            with self.assertRaises(FileExistsError):
                portable_file_clis.export_verified_apps(workspace, destination, apps, {"other"})
            self.assertEqual({path.name for path in destination.iterdir()}, required)

            link = root / "link"
            missing = root / "missing"
            link.symlink_to(missing)
            with self.assertRaises(FileExistsError):
                portable_file_clis.export_verified_apps(workspace, link, apps, required)
            self.assertTrue(link.is_symlink())
            self.assertFalse(missing.exists())

            failed = root / "failed-export"
            program = workspace / "second" / "second"
            program.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "differs from the verified executable"):
                portable_file_clis.export_verified_apps(workspace, failed, apps, required)
            self.assertFalse(failed.exists())
            program.unlink()
            with self.assertRaises(FileNotFoundError):
                portable_file_clis.export_verified_apps(workspace, failed, apps, required)
            self.assertFalse(failed.exists())

    def test_missing_required_app_is_reported_without_export(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            compiler, destination = root / "compiler", root / "export"
            compiler.write_bytes(b"test compiler")
            args = ["portable_file_clis", "--binary", str(compiler), "--components",
                    "--require-app", "unavailable", "--export-required-apps", str(destination)]
            output = StringIO()
            apps = {"present": {"verified": 1}, "unavailable": {"skipped": "missing test input"}}
            with (patch.object(sys, "argv", args), redirect_stdout(output),
                  patch.object(portable_file_clis, "artifact_architecture", return_value="arm64"),
                  patch.object(portable_file_clis, "check_components", return_value=apps)):
                self.assertEqual(portable_file_clis.main(), 1)
            self.assertEqual(json.loads(output.getvalue())["required_unverified"], ["unavailable"])
            self.assertFalse(destination.exists())
