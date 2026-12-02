"""Replay and grade the same file CLI examples on a supported native target."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from os import environ, readlink
from pathlib import Path
import re
from shutil import copy, rmtree
from subprocess import run
import sys
from tarfile import open as open_tar
from tempfile import TemporaryDirectory

from benchmarks.files import frame_filter, hex_decode, histogram, rle_decode
from benchmarks.files.components import publish_component
from benchmarks.files.file_cli import STAGES, grade
from benchmarks.support import ROOT
from benchmarks.native.portable_artifacts import artifact_architecture


WORKLOADS = (
    ("hex", hex_decode),
    ("rle", rle_decode),
    ("histogram", histogram),
    ("frame-filter", frame_filter),
)


def replay(binary, directory, example, grader):
    directory.mkdir()
    graph = directory / "program.spg.json"
    operations = ROOT / "examples" / f"{example}.jsonl"
    replayed = run([binary, "session", graph.name], cwd=directory, input=operations.read_bytes(),
                   capture_output=True, timeout=90)
    if replayed.returncode:
        raise ValueError((example, replayed.returncode, replayed.stderr.decode(errors="replace")))
    cases = {}
    for stage in STAGES:
        path = directory / stage
        report = grade(path, directory, grader.workload(stage), grader.FILENAMES, 1,
                       audit_output_writes=grader is frame_filter)
        tests = report["cases"]
        writes = report.get("output_write_probe", {}).get("cases", [])
        cases[stage] = dict(native=len(tests), writes=len(writes),
                            failures=[row for row in (*tests, *writes) if not row["passed"]])
    return dict(spg_sha256=sha256(graph.read_bytes()).hexdigest(), stages=cases)


def deliver_component(binary, directory, component, architecture, spec):
    directory.mkdir()
    graph = directory / "app.spg.json"
    program = directory / component.parent.name
    result = publish_component(binary, graph, component)
    local = directory / component.name
    expected = sum(
        node["kind"] == "requirement" and node.get("retained", False)
        and (node.get("exit_code") is not None or node.get("expected_result") is not None)
        for node in spec["nodes"].values()
    )
    verified = len(result.get("verified_requirements", []))
    if not expected or expected != verified:
        raise ValueError(f"expected {expected} retained native requirements and verified {verified}")
    artifact_architecture(program, expected=architecture)
    return dict(
        source_sha256=sha256(local.read_bytes()).hexdigest(),
        spg_sha256=sha256(graph.read_bytes()).hexdigest(),
        executable_sha256=result["artifact"]["sha256"],
        verified=verified,
    )


def check_components(binary, workspace, architecture):
    apps = {}
    cpu = "aarch64" if architecture == "arm64" else architecture
    triple = f"{cpu}-{'unknown-linux-gnu' if sys.platform == 'linux' else 'apple-darwin'}"
    for component in sorted(ROOT.glob("apps/*/*.component.json")):
        name = component.parent.name
        if name in apps:
            raise ValueError(f"multiple components for application {name}")
        try:
            spec = json.loads(component.read_bytes())
            archives = [node for node in spec["nodes"].values() if node["kind"] == "native_archive"]
            if any("targets" in archive and triple not in archive["targets"] for archive in archives):
                apps[name] = dict(skipped=f"no approved native archive for {triple}")
            elif archives and not environ.get("MIZUME_NATIVE_ARCHIVES"):
                apps[name] = dict(skipped="MIZUME_NATIVE_ARCHIVES was not supplied")
            else:
                apps[name] = deliver_component(binary, workspace / name, component, architecture, spec)
        except (OSError, ValueError) as error:
            apps[name] = dict(failure=str(error))
    if not apps:
        raise ValueError("no application components found")
    return apps


def export_verified_apps(workspace, destination, apps, required):
    destination.mkdir(mode=0o700)
    try:
        for name in sorted(required):
            program = destination / name
            copy(workspace / name / name, program)
            with program.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
            if digest != apps[name]["executable_sha256"] or not (program.stat().st_mode & 0o111):
                raise ValueError(f"Exported application differs from the verified executable: {name}")
    except BaseException:
        rmtree(destination, ignore_errors=True)
        raise


def verified_source(source_archive):
    with source_archive.open("rb") as stream:
        archive_sha256 = file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        with open_tar(fileobj=stream, mode="r:") as archive:
            commit = checked_source_members(archive)
    return commit, archive_sha256


def checked_source_members(archive):
    commit = archive.pax_headers.get("comment", "")
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Use an unprefixed Git source tar made from the candidate commit")
    for member in archive:
        relative = Path(member.name)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"Unsafe source path: {member.name}")
        local = ROOT / relative
        if not local.parent.resolve().is_relative_to(ROOT):
            raise ValueError(f"Source path leaves the verification tree: {relative}")
        if member.isdir():
            matches = local.is_dir() and not local.is_symlink()
        elif member.issym():
            matches = local.is_symlink() and readlink(local) == member.linkname
        elif member.isfile() and local.is_file() and not local.is_symlink():
            with local.open("rb") as checked, archive.extractfile(member) as expected:
                same_mode = (local.stat().st_mode & 0o111) == (member.mode & 0o111)
                matches = same_mode and file_digest(checked, "sha256").digest() == file_digest(expected, "sha256").digest()
        else:
            matches = False
        if not matches:
            raise ValueError(f"Source tar differs from the verification tree at {relative}")
    return commit


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True, help="exact Mizume executable to verify")
    parser.add_argument("--components", action="store_true",
                        help="deliver current applications and verify their retained native requirements")
    parser.add_argument("--require-app", action="append", default=[], metavar="NAME",
                        help="fail unless the named component is delivered and verified (repeatable)")
    parser.add_argument("--export-required-apps", type=Path, metavar="DIRECTORY",
                        help="copy verified required executables to a new directory after a successful check")
    parser.add_argument("--source-archive", type=Path,
                        help="verify the unpacked source and record its Git commit and archive SHA-256")
    args = parser.parse_args()
    if (args.require_app or args.source_archive) and not args.components:
        parser.error("--require-app and --source-archive require --components")
    if args.export_required_apps and not args.require_app:
        parser.error("--export-required-apps requires --components and --require-app")
    source = verified_source(args.source_archive) if args.source_archive else None
    binary = args.binary.resolve()
    architecture = artifact_architecture(binary)
    target = f"{sys.platform} {architecture}"
    required = set(args.require_app)
    with TemporaryDirectory(prefix="mizume-portable-file-clis-") as temp:
        workspace = Path(temp)
        if args.components:
            apps = check_components(binary, workspace, architecture)
            failed = any("failure" in app for app in apps.values())
        else:
            apps = {name: replay(binary, workspace / name, name, workload) for name, workload in WORKLOADS}
            failed = any(stage["failures"] for app in apps.values() for stage in app["stages"].values())
        missing = sorted(name for name in required if not apps.get(name, {}).get("verified"))
        failed |= bool(missing)
        if args.export_required_apps and not failed:
            try:
                export_verified_apps(workspace, args.export_required_apps, apps, required)
            except (OSError, ValueError) as error:
                print(f"Could not export required applications: {error}", file=sys.stderr)
                failed = True
    report = dict(target=target, binary_sha256=sha256(binary.read_bytes()).hexdigest(), apps=apps)
    if source is not None:
        report["source_commit"], report["source_archive_sha256"] = source
    if required:
        report["required_unverified"] = missing
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
