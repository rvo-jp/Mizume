"""Measure saved graph and query costs after sharing the JSON parser."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import platform
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory

from benchmarks.support import ROOT, call, exchange

VERSIONS = ("3a655bc", "0b78c226")
COMPONENT = "apps/jsonl-check/checker.component.json"
SOURCES = (COMPONENT, "stdlib/text.spg.json", "stdlib/io.spg.json")
REQUESTS = {
    "public_signature": ("overview", dict(view="public_api", module="json", names=["check_json"])),
    "selected_body": ("overview", dict(module="json", names=["check_json"], include_nodes=True)),
    "retained_execution": ("verify", dict(summary=True)),
}


def version_file(revision, path):
    return check_output(["git", "show", f"{revision}:{path}"], cwd=ROOT, timeout=15)


def create_graph(binary, workspace, revision):
    folder = workspace / revision
    folder.mkdir()
    for path in SOURCES:
        (folder / Path(path).name).write_bytes(version_file(revision, path))
    component = Path(COMPONENT).name
    graph = folder / "checker.spg.json"
    artifact = folder / "jsonl-check"
    reply, receipt = call(binary, graph, "deliver", dict(
        revision=0, output=artifact.name,
        edits=[dict(op="assemble_component", component=component)],
    ))
    if reply["isError"]:
        raise ValueError(receipt)
    content = graph.read_bytes()
    return graph, dict(
        source_commit=check_output(["git", "rev-parse", revision], cwd=ROOT, text=True).strip(),
        spg_bytes=len(content), spg_sha256=sha256(content).hexdigest(),
        graph_nodes=len(json.loads(content)["nodes"]), executable_bytes=artifact.stat().st_size,
        retained_observations=len(receipt["verified_requirements"]),
    )


def benchmark(binary):
    with TemporaryDirectory(prefix="mizume-json-import-") as d:
        workspace = Path(d)
        revisions = {version: create_graph(binary, workspace, version) for version in VERSIONS}
        results = {version: facts for version, (_, facts) in revisions.items()}
        counts = {row["retained_observations"] for row in results.values()}
        if counts != {11}:
            raise ValueError(results)
        for label, request in REQUESTS.items():
            repetitions = 11 if label == "retained_execution" else 31
            trials = {version: [] for version in VERSIONS}
            for index in range(repetitions + 1):
                order = VERSIONS if index % 2 == 0 else VERSIONS[::-1]
                for version in order:
                    graph, _ = revisions[version]
                    wire, (event,), (body,) = exchange(binary, graph, [request])
                    if event["result"]["isError"]:
                        raise ValueError(body)
                    selected = {"public_signature": "functions", "selected_body": "roots"}.get(label)
                    if selected is not None and not body.get(selected):
                        raise ValueError(body)
                    if index:
                        trials[version].append(wire)
            for version, observations in trials.items():
                samples = [trial["seconds"] for trial in observations]
                if len({(x["request_bytes"], x["response_bytes"]) for x in observations}) != 1:
                    raise ValueError("the wire sizes changed between identical requests")
                results[version][label] = dict(
                    request_bytes=observations[0]["request_bytes"],
                    response_bytes=observations[0]["response_bytes"],
                    median_ms=1000 * median(samples),
                    samples_ms=[1000 * seconds for seconds in samples],
                )
    return dict(host=platform.platform(), versions=results)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    args.report.write_text(json.dumps(benchmark(args.binary.resolve(strict=True)), indent=2) + "\n")


if __name__ == "__main__":
    main()
