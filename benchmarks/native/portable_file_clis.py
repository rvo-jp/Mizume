"""Replay and grade the same file CLI examples on a supported native target."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from subprocess import run
import sys
from tempfile import TemporaryDirectory

from benchmarks.files import frame_filter, hex_decode, histogram, rle_decode
from benchmarks.files.file_cli import STAGES, grade
from benchmarks.support import ROOT, call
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


def deliver_component(binary, directory, component, architecture):
    directory.mkdir()
    local = directory / component.name
    copyfile(component, local)
    spec = json.loads(local.read_bytes())
    dependencies = sorted({item["source"]["snapshot"] for item in spec.get("dependencies", [])})
    for dependency in dependencies:
        copyfile(ROOT / "stdlib" / dependency, directory / dependency)
    expected = sum(
        node["kind"] == "requirement" and node.get("retained", False)
        and (node.get("exit_code") is not None or node.get("expected_result") is not None)
        for node in spec["nodes"].values()
    )
    graph = directory / "app.spg.json"
    program = directory / component.parent.name
    reply, result = call(binary, graph, "deliver", dict(
        revision=0, output=program.name,
        edits=[dict(op="assemble_component", component=local.name)],
    ))
    if reply["isError"]:
        raise ValueError(result)
    verified = len(result.get("verified_requirements", []))
    if not expected or expected != verified:
        raise ValueError(f"expected {expected} retained native requirements and verified {verified}")
    artifact = result.get("artifact", {})
    if artifact.get("status") != "published":
        raise ValueError(f"verified artifact was not published: {artifact}")
    executable_digest = sha256(program.read_bytes()).hexdigest()
    if artifact.get("sha256") != executable_digest:
        raise ValueError("published executable differs from the verified artifact")
    artifact_architecture(program, expected=architecture)
    return dict(
        source_sha256=sha256(local.read_bytes()).hexdigest(),
        spg_sha256=sha256(graph.read_bytes()).hexdigest(),
        executable_sha256=executable_digest,
        verified=verified,
    )


def check_components(binary, workspace, architecture):
    apps = {}
    for component in sorted(ROOT.glob("apps/*/*.component.json")):
        name = component.parent.name
        if name in apps:
            raise ValueError(f"multiple components for application {name}")
        try:
            apps[name] = deliver_component(binary, workspace / name, component, architecture)
        except (OSError, ValueError) as error:
            apps[name] = dict(failure=str(error))
    if not apps:
        raise ValueError("no application components found")
    return apps


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--components", action="store_true",
                        help="deliver current applications and verify their retained native requirements")
    args = parser.parse_args()
    binary = args.binary.resolve()
    architecture = artifact_architecture(binary)
    target = f"{sys.platform} {architecture}"
    with TemporaryDirectory(prefix="mizume-portable-file-clis-") as temp:
        workspace = Path(temp)
        if args.components:
            apps = check_components(binary, workspace, architecture)
            failed = any("failure" in app for app in apps.values())
        else:
            apps = {name: replay(binary, workspace / name, name, workload) for name, workload in WORKLOADS}
            failed = any(stage["failures"] for app in apps.values() for stage in app["stages"].values())
    print(json.dumps(dict(target=target, binary_sha256=sha256(binary.read_bytes()).hexdigest(), apps=apps),
                     indent=2, sort_keys=True))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
