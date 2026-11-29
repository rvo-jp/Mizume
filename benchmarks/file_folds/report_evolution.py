"""Add a public observation while the renderer and earlier observations stay approved."""

from argparse import ArgumentParser
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.support import call, commit, git, submit

from .report_definition import Observation, Prior, prepare
from .report_definition_cases import LIMIT, WINDOW, csv_data, csv_machine
from .utf8_report import inspect


def settings():
    return dict(consume_invalid=False, error_at_offender=False, capacity=WINDOW,
                limit=LIMIT, example=(b"a,b\n1,2\n", (1, 0, 4, 8)))


def publication(binary, graph, output, revision, edits=()):
    reply, result = call(binary, graph, "deliver", dict(
        revision=revision, output=output, edits=edits, fold_parallel_lanes=4))
    return reply["isError"], result


def stage(graph, source, old, observation, ancestor):
    content = graph.read_bytes()
    if sha256(content).hexdigest() != source:
        raise ValueError("the baseline contains edits outside the approved declaration")
    snapshot = json.loads(content)
    _, observations, *_ = csv_data()
    machine = csv_machine(observe_blank=True)
    retained = Prior(snapshot, old.anchors, set(map(int, snapshot["nodes"])))
    render_fields = [obs.name for obs in observations if obs.kind != "valid"]
    staged = prepare(machine, (observation, *observations), **settings(),
                     prior=retained, file_fields=render_fields)
    if any(staged.fields[name] != id for name, id in old.fields.items()):
        raise ValueError("the revision cannot reallocate an approved result field")
    if any(staged.anchors[name] != id for name, id in old.anchors.items()):
        raise ValueError("the revision cannot reallocate the approved boundary")
    protect = (
        dict(commit=ancestor, domain=dict(direction="extend", accept=old.fields["accepted"])),
        dict(commit=ancestor, field=old.fields["accepted"]),
    )
    edits = staged.edits.requests[1:]
    edits.extend(dict(op="insert", node=dict(kind="requirement", statement="Preserve the old public report",
                 retained=True, targets=[staged.function], preserve_result_from=policy)) for policy in protect)
    return staged, edits


def trial_revision(binary, root, output, edits):
    stage = root / f"{output}-candidate"
    git(root, "clone", "--quiet", "--local", "--no-hardlinks", ".", str(stage))
    candidate = stage / "program.spg.json"
    revision = json.loads(candidate.read_bytes())["revision"]
    submit(binary, candidate, [dict(op="begin", revision=revision), *edits, dict(op="commit")])
    failed, response = publication(binary, candidate, output, revision + 1)
    return candidate, failed, response


def cases(binary, root):
    graph = root / "program.spg.json"
    machine, observations, *_ = csv_data()
    old = prepare(machine, observations, **settings())
    old.edits.commit(binary, graph)
    git(root, "init", "--quiet")
    ancestor = commit(root, "Approve the existing CSV report")
    original = graph.read_bytes()
    fingerprint = sha256(original).hexdigest()
    new_metric = Observation("empty_data_records", "count", "blank_end", after="row_end")
    with patch.dict(os.environ, {"MIZUME_Z3": str(root / "no-z3")}):
        failed, base = publication(binary, graph, "old-report", 1)
        assert not failed, base
        staged, edits = stage(graph, fingerprint, old, new_metric, ancestor)
        # Deliberately misroute the old quoted-LF observation while keeping the shape and the sample.
        snapshot = json.loads(original)
        prior = Prior(snapshot, old.anchors, set(map(int, snapshot["nodes"])))
        corrupted = tuple(replace(item, event="blank_end") if item.name == "quoted_lf" else item
                          for item in observations)
        broken = prepare(csv_machine(observe_blank=True), (new_metric, *corrupted),
                         **settings(), prior=prior,
                         file_fields=[item.name for item in observations if item.kind != "valid"])
        fault = broken.edits.requests[1:] + [
            item for item in edits if item["op"] == "insert" and "preserve_result_from" in item["node"]
        ]
        rejected, failed, refusal = trial_revision(binary, root, "fault", fault)
        assert failed, refusal
        witness = next((item["result_equivalence"] for item in refusal["diagnostics"]
                        if item.get("code") == "result_equivalence_failed"), None)
        assert witness is not None, refusal
        assert graph.read_bytes() == original and not (rejected.parent / "fault").exists()

        accepted, failed, revised = trial_revision(binary, root, "new-report", edits)
        assert not failed, revised
        assert len(revised["verified_result_equivalence"]) == 2, revised
        revised_graph = json.loads(accepted.read_bytes())
        id = staged.fields[new_metric.name]
        record = staged.anchors["result"]
        inputs = [
            (b"", 0), (b"\n", 0), (b"\nx\n", 0), (b"x\n\n", 1),
            (b"\r\n\r\n\n", 2), (b'"",\n"",\n\n', 1),
            (b'"h\ni"\r\n\r\n""\r\n\r\n', 2),
        ]
        observations = [dict(op="insert", node=dict(kind="requirement",
                            statement="Count only empty data records", retained=True, targets=[old.function],
                            inputs=[list(blob)], expected_result=dict(record=record, fields={id: count})))
                        for blob, count in inputs]
        reply, measured = call(binary, accepted, "apply", dict(revision=2, edits=observations, verify=True))
        assert not reply["isError"], (reply, measured)
        assert len(measured["verified_result_equivalence"]) == 2, measured
        for blob, _ in inputs:
            before, after = (inspect(Path(report["artifact"]["output"]), root, blob) for report in (base, revised))
            assert before == after, (blob, before, after)
        assert graph.read_bytes() == original
        modified = accepted.read_bytes()
        accepted.write_bytes(modified + b"\n")
        try:
            stage(accepted, sha256(modified).hexdigest(), staged, new_metric, ancestor)
        except ValueError:
            rejected_outside_edits = True
        else:
            raise AssertionError("reconstruction accepted an unapproved edit to its baseline")

    return dict(old_fields=old.fields, new_fields=staged.fields, old_function=old.function,
                native_cases=len(inputs), retained_proofs=2, emerged_edits=len(edits), witness=witness,
                rejected_outside_edits=rejected_outside_edits,
                nodes_before=len(json.loads(original)["nodes"]), nodes_after=len(revised_graph["nodes"]))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-report-evolution-") as path:
        print(json.dumps(cases(args.mizume.resolve(), Path(path)), indent=2))
