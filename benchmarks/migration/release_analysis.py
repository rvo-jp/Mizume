"""Compare release latency, peak memory, diagnostics, and artifacts before and after sharing graph analysis."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import tempfile

from benchmarks.migration.api_migration import GraphEdits
from benchmarks.migration.migration_transport import rpc_request
from benchmarks.native.native_format import library_name
from benchmarks.native.native_process import measured


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def seed(binary, directory, artifact, functions):
    directory.mkdir()
    project = directory / "release.spg.json"
    edits = GraphEdits()
    result = edits.integer(7)
    main = edits.function("result", [], result)
    if artifact == "executable":
        edits.requests.append(dict(op="set_entry", entry=main))
        edits.node("requirement", statement="Return exit code seven", targets=[main], exit_code=7, retained=True)
    else:
        edits.node("module", name="public", functions=[main], exports=[main])
        exported = edits.node("c_export", symbol="result", function=main, arity=0)
        edits.node("requirement", statement="Return seven over the C boundary", targets=[exported],
                   expected_result=7, retained=True)
    for index in range(functions):
        unrelated = edits.integer(index)
        edits.function(f"unrelated_{index}", [], unrelated)
    edits.commit(binary, project)
    for command in (
        ("init", "-q"), ("add", project.name),
        ("-c", "user.name=Benchmark", "-c", "user.email=benchmark@example.invalid", "commit", "-qm", "Reference"),
    ):
        subprocess.run(["git", "-C", directory, *command], check=True, capture_output=True, timeout=30)
    approved = subprocess.check_output(["git", "-C", directory, "rev-parse", "HEAD"], text=True).strip()
    output = "product" if artifact == "executable" else library_name("product")
    request = dict(revision=1, output=output, artifact=artifact,
                   edits=[dict(op="replace", id=unrelated, node=dict(kind="i32", value=-1))])
    alternative = GraphEdits(revision=1, next_id=edits.next_id)
    left, right = alternative.integer(3), alternative.integer(4)
    equivalent = [*alternative.requests[1:], dict(op="replace", id=result,
                                                   node=dict(kind="binary", op="add", left=left, right=right))]
    cases = {
        "publish": (request, None),
        "approved": (dict(request, preserve_from=approved), None),
        "approved_affected": (dict(request, preserve_from=approved, edits=equivalent), None),
        "republish": (dict(request, edits=[]), None),
        "revision_conflict": (dict(request, revision=0), "stale_revision"),
        "invalid_type": (dict(request, edits=[dict(op="replace", id=result, node=dict(kind="bool", value=True))]),
                         "type_mismatch"),
        "rejected_example": (dict(request, edits=[dict(op="replace", id=result, node=dict(kind="i32", value=8))]),
                             "acceptance_failed" if artifact == "executable" else "function_example_failed"),
    }
    return cases, project.name


def publish(binary, seed_dir, directory, project_name, request, code):
    shutil.copytree(seed_dir, directory)
    project = directory / project_name
    with tempfile.TemporaryFile() as input_file, tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        input_file.write(rpc_request("deliver", request))
        input_file.seek(0)
        status, metrics = measured([binary, "mcp", project], cwd=directory, timeout=90,
                                   stdin=input_file, stdout=output, stderr=errors)
        errors.seek(0)
        stderr = errors.read().decode()
        if status:
            raise ValueError(f"Mizume exited with {status}: {stderr[:400]}")
        output.seek(0)
        _, response = map(json.loads, output)
    report = response["result"]
    body = json.loads(report["content"][0]["text"])
    artifact = directory / request["output"]
    if code is None:
        if (report["isError"] or body["revision"] != request["revision"] + bool(request["edits"])
                or body["artifact"]["status"] != "published"):
            raise ValueError(body)
        body["artifact"]["output"] = artifact.name
    elif (not report["isError"] or body["diagnostics"][0]["code"] != code or artifact.exists()
          or project.read_bytes() != (seed_dir / project_name).read_bytes()):
        raise ValueError(body)
    outcome = dict(receipt=body, graph_sha256=sha256(project),
                   artifact_sha256=sha256(artifact) if artifact.exists() else None)
    calls = [line.removeprefix("MIZUME_ANALYSIS ") for line in stderr.splitlines()
             if line.startswith("MIZUME_ANALYSIS ")]
    return outcome, metrics, calls


def benchmark(root, binaries, trace, functions, repetitions):
    rows = []
    for artifact in ("executable", "dylib"):
        base = root / artifact
        cases, project = seed(binaries[0], base, artifact, functions)
        for name, (request, code) in cases.items():
            durations, memory, calls = [[], []], [[], []], [[], []]
            outcome = None
            for trial in range(repetitions if code is None else 1):
                for arm in (range(2) if trial % 2 == 0 else reversed(range(2))):
                    location = root / f"{artifact}-{name}-{trial}-{arm}"
                    result, metrics, _ = publish(binaries[arm], base, location, project, request, code)
                    shutil.rmtree(location)
                    if outcome is not None and result != outcome:
                        raise ValueError((artifact, name, outcome, result))
                    outcome = result
                    durations[arm].append(round(metrics["wall_ns"] / 1e9, 6))
                    memory[arm].append(metrics["max_rss_bytes"])
            if trace:
                for arm, binary in enumerate(trace):
                    result, _, calls[arm] = publish(binary, base, root / f"{artifact}-{name}-trace-{arm}",
                                                   project, request, code)
                    if result != outcome or not calls[arm]:
                        raise ValueError((artifact, name, outcome, result, calls[arm]))
            rows.append(dict(artifact=artifact, scenario=name, diagnostic=code,
                             graph_sha256=outcome["graph_sha256"], artifact_sha256=outcome["artifact_sha256"],
                             seconds=durations, median_seconds=list(map(statistics.median, durations)),
                             peak_rss_bytes=memory, median_peak_rss_bytes=list(map(statistics.median, memory)),
                             **({"analysis_calls": calls} if trace else {})))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", nargs=2, type=Path, metavar="BINARY", help="baseline then candidate")
    parser.add_argument("--trace", nargs=2, type=Path, metavar="BINARY", help="binaries instrumented at analyze")
    parser.add_argument("--functions", type=int, default=2000)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.functions < 1 or args.repetitions < 1:
        parser.error("functions and repetitions must be positive")
    binaries = [path.resolve() for path in args.binaries]
    trace = [path.resolve() for path in args.trace] if args.trace else None
    with tempfile.TemporaryDirectory() as directory:
        rows = benchmark(Path(directory).resolve(), binaries, trace, args.functions, args.repetitions)
    print(json.dumps(dict(host=platform.platform(), functions=args.functions, repetitions=args.repetitions,
                          binary_sha256=list(map(sha256, binaries)), rows=rows), indent=2))


if __name__ == "__main__":
    main()
