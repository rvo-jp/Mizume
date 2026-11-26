"""Calibrate typed observation onboarding using existing uncompress2 fixtures."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.zlib_count_contract import (
    FILL, RELEASES, bind, build, command, fixtures,
)
from benchmarks.migration.api_migration import ROOT
from benchmarks.recovery.draft_recovery import exchange

SYMBOL = "uncompress2"
STATEMENT = "Preserve the C status, input and output lengths, and output bytes"
TAGS = ("v1.2.9", "v1.3.2")
BINDINGS = [
    {"kind": "bytes", "address": 0, "length": 1},
    {"kind": "bytes", "address": 2, "length": 3},
]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def apply(binary, graph, revision, edits):
    inputs = dict(revision=revision, edits=edits, receipt="summary")
    wire, events, reports = exchange(binary, graph, [("apply", inputs)])
    if events[0]["result"]["isError"]:
        raise ValueError(reports[0])
    return reports[0], {**wire, "edits": len(edits)}


def run(binary, repository, work):
    libraries = {
        tag: build(repository, tag, RELEASES[tag][0], work / tag, "clang")
        for tag in TAGS
    }
    images = {tag: Path(image._name) for tag, image in libraries.items()}
    headers = {tag: work / tag / "zlib.h" for tag in TAGS}
    old, new = TAGS
    cases = list(fixtures())
    graph = work / "observed.spg.json"
    manual = work / "explicit.spg.json"
    receipt, setup = apply(binary, graph, 0, [{
        "op": "declare_c_contracts",
        "header": f"{old}/zlib.h",
        "module": "decoder",
        "contracts": [{
            "symbol": SYMBOL,
            "arguments": BINDINGS,
            "returned_lengths": [
                {"parameter": 0, "name": "written"},
                {"parameter": 1, "name": "consumed"},
            ],
        }],
    }])
    declared, = receipt["refactorings"][0]["declared_contracts"]
    export, result = declared["export"], declared["result"]
    written, consumed = (field["field"] for field in result["lengths"])
    manual.write_bytes(graph.read_bytes())
    baseline = graph.read_bytes()

    probes = []
    for plain, compressed, tail, capacity in cases:
        probes.append(dict(statement=STATEMENT, inputs=[
            {"output": {"initial": [FILL[0]] * capacity}},
            list(compressed + tail),
        ]))
    input_suite = work / "inputs.json"
    input_suite.write_text(json.dumps(dict(export=export, cases=probes), separators=(",", ":")))
    proposal = work / "recorded.json"
    started = monotonic()
    proposal.write_bytes(command([binary, "observe-library", graph, images[old], headers[old], input_suite], work))
    observation_seconds = monotonic() - started
    observed = json.loads(proposal.read_bytes())
    if (observed["library_sha256"] != digest(images[old])
            or len(observed["cases"]) != len(cases) or baseline != graph.read_bytes()):
        raise ValueError("observation must be tied to the old artifact and leave the project intact")

    explicit = []
    strong_oracle = bind(libraries[old], SYMBOL)
    source_capture_started = monotonic()
    independent = [strong_oracle(case) for case in cases]
    source_capture_seconds = monotonic() - source_capture_started
    for probe, case, captured, (status, produced, received, output_digest) in zip(
        probes, cases, observed["cases"], independent, strict=True
    ):
        plain, _, _, capacity = case
        expected_bytes = plain[:capacity] + FILL * max(0, capacity - len(plain))
        actual_bytes = bytes(captured["inputs"][0]["output"]["expected"])
        values = {str(result["returned"]): status, str(written): {"size": produced},
                  str(consumed): {"size": received}}
        expected_result = dict(record=result["record"], fields=values)
        if (captured["expected_result"] != expected_result or actual_bytes != expected_bytes
                or sha256(actual_bytes).hexdigest() != output_digest):
            raise ValueError("recorded bytes and lengths must agree with the independent C layout and data")
        explicit.append(dict(op="insert", node=dict(
            kind="requirement", statement=STATEMENT, targets=[export], retained=True,
            inputs=[{"output": dict(probe["inputs"][0]["output"], expected=list(expected_bytes))},
                    probe["inputs"][1]], expected_result=expected_result,
        )))
    revision = receipt["revision"]
    _, explicit_wire = apply(binary, manual, revision, explicit)
    incorporated, retention = apply(binary, graph, revision, [
        dict(op="retain_c_observations", observations=proposal.name)
    ])
    retained = incorporated["refactorings"][0]["retained_c_observations"]["requirements"]
    if len(retained) != len(cases) or graph.read_bytes() != manual.read_bytes():
        raise ValueError("the two workflows must retain exactly the same graph data and conditions")

    inspections = {}
    for tag in TAGS:
        started = monotonic()
        audit = json.loads(command([binary, "check-library", graph, images[tag], headers[tag]], work))
        image = audit["baseline_evidence"]["library"]
        if image["passed"] != retained or image["sha256"] != digest(images[tag]):
            raise ValueError("the native audit should verify and bind all approved conditions")
        inspections[tag] = dict(examples=audit["checked_examples"], seconds=round(monotonic()-started, 6),
                                image_sha256=image["sha256"], header_sha256=digest(headers[tag]),
                                commit=RELEASES[tag][0])
    return dict(
        host=platform.platform(), processor_sha256=digest(binary), cases=len(cases),
        contract_setup=setup, observation_seconds=round(observation_seconds, 6),
        reference_in_process_seconds=round(source_capture_seconds, 6),
        probe_file_bytes=input_suite.stat().st_size, proposal_file_bytes=proposal.stat().st_size,
        retained_snapshot_bytes=graph.stat().st_size, explicit_apply=explicit_wire,
        retention_apply=retention, audits=inspections,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zlib", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-zlib-observation-") as directory:
        result = run(args.binary.resolve(), args.zlib.resolve(), Path(directory).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
