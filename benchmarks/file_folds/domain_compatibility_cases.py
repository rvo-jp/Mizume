"""Calibrate accepting more bytes while preserving every old accepted result."""

from argparse import ArgumentParser
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.support import call, commit, git

from .report_definition import assemble
from .report_definition_cases import LIMIT, WINDOW, utf8_data


def test(binary, root):
    machine, observations, *_ = utf8_data()
    lead = machine.rows[0]
    refuse = lead[255]

    def variant(name, rows):
        path = root / name
        target, fields, _, _ = assemble(binary, path, replace(machine, rows=rows), observations,
            consume_invalid=True, error_at_offender=False, capacity=WINDOW, limit=LIMIT,
            example=(b"a", (1,1,-1)))
        return path, target, fields

    old_row = tuple([*lead[:128], *[refuse] * 128])
    old, function, fields = variant("program.spg.json", (old_row, *machine.rows[1:]))
    git(root, "init", "--quiet")
    approved = commit(root, "Approve the ASCII profile")
    wide, current, columns = variant("extended.spg.json", machine.rows)
    assert (current, columns) == (function, fields)
    old.write_bytes(wide.read_bytes())

    def review(direction, *, protected=True):
        domain = dict(direction=direction, accept=fields["accepted"],
                      fields=[fields["points"], fields["units"]] if protected else [])
        reply, result = call(binary, old, "review", dict(
            base_commit=approved, section="equivalence", target=function, domain=domain))
        assert not reply["isError"], result
        return result["domain_compatibility"]

    def changed(name, replacement):
        row = [*lead]
        row[ord("M")] = replacement
        path, current, columns = variant(name, (tuple(row), *machine.rows[1:]))
        assert (current, columns) == (function, fields)
        old.write_bytes(path.read_bytes())

    with patch.dict(os.environ, {"MIZUME_Z3": str(root / "missing-z3")}):
        widened = review("extend")
        assert widened["status"] == "equivalent", widened
        narrowed = review("restrict")
        assert narrowed["status"] == "different", narrowed
        assert bytes(narrowed["inputs"][0]).decode("utf-8") == "\x80", narrowed
        changed("loses_old_input.spg.json", refuse)
        rejected_language = review("extend")
        assert rejected_language["status"] == "different" and rejected_language["inputs"] == [[77]], rejected_language
        both = lead[ord("M")]
        next_weights = tuple((name, 2 if name == "utf16_width" else weight) for name, weight in both.events)
        changed("loses_old_units.spg.json", replace(both, events=next_weights))
        rejected_output = review("extend")
        assert rejected_output["status"] == "different" and rejected_output["inputs"] == [[77]], rejected_output
        assert review("extend", protected=False)["status"] == "equivalent"
        assert call(binary, old, "review", dict(base_commit=approved, section="equivalence", target=function,
            domain=dict(accept=fields["units"], direction="extend", fields=[])))[0]["isError"]
    old.write_bytes(wide.read_bytes())
    git(root, "add", old.name)
    git(root, "commit", "--quiet", "-m", "Approve the RFC byte grammar for classification")
    normative = git(root, "rev-parse", "HEAD").stdout.strip()
    preserved = dict(commit=approved, domain=dict(direction="extend", accept=fields["accepted"]))
    requirement_id = json.loads(old.read_bytes())["next_id"]
    requirement = dict(kind="requirement", statement="Preserve the ASCII profile as acceptance extends",
                       retained=True, targets=[function], preserve_result_from=preserved)
    protected = dict(op="insert", node=requirement)
    exact_language = dict(op="insert", node=requirement | dict(
        statement="Accept exactly the sequences of the approved RFC grammar",
        preserve_result_from=dict(commit=normative, field=fields["accepted"])))
    whole = dict(op="insert", node=requirement | dict(preserve_result_from=approved))
    with patch.dict(os.environ, {"MIZUME_Z3": str(root / "missing-z3")}):
        response, receipt = call(binary, old, "deliver", dict(
            revision=1, output="published", edits=[protected, exact_language], fold_parallel_lanes=4))
        assert not response["isError"], receipt
        assert receipt["verified_result_equivalence"] == [requirement_id, requirement_id + 1], receipt
        # The successful directional check cannot be reused as full equality.
        snapshot = old.read_bytes()
        response, separate = call(binary, old, "deliver", dict(revision=2, output="whole", edits=[whole]))
        assert response["isError"], separate
        diagnostic, = separate["diagnostics"]
        assert diagnostic["code"] == "result_equivalence_failed", diagnostic
        assert diagnostic["result_equivalence"]["requirement"] != requirement_id, diagnostic
        assert old.read_bytes() == snapshot and not (root / "whole").exists()

        snapshot_nodes = json.loads(snapshot)["nodes"]
        table_id = min(int(id) for id, node in snapshot_nodes.items() if node["kind"] == "i32_table")
        table = snapshot_nodes[str(table_id)]
        cells = [*table["values"]]
        cells[77] = cells[255]
        edit = dict(op="replace", id=table_id, node=table | {"values": cells})
        response, refusal = call(binary, old, "deliver", dict(revision=2, output="fault", edits=[edit]))
        assert response["isError"], refusal
        diagnostic = next(item for item in refusal["diagnostics"]
            if item.get("result_equivalence", {}).get("requirement") == requirement_id)
        assert diagnostic["code"] == "result_equivalence_failed", diagnostic
        assert diagnostic["result_equivalence"]["domain"] == preserved["domain"], diagnostic
        assert diagnostic["result_equivalence"]["inputs"] == [[77]], diagnostic
        assert old.read_bytes() == snapshot and not (root / "fault").exists()

        accepts_extra = [*table["values"]]
        accepts_extra[255] = accepts_extra[97]
        edit = dict(op="replace", id=table_id, node=table | {"values": accepts_extra})
        response, preview = call(binary, old, "apply", dict(revision=2, edits=[edit]))
        assert not response["isError"], preview
        assert review("extend")["status"] == "equivalent"
        old.write_bytes(snapshot)
        response, refusal = call(binary, old, "deliver", dict(revision=2, output="overbroad", edits=[edit]))
        assert response["isError"], refusal
        diagnostic, = refusal["diagnostics"]
        assert diagnostic["result_equivalence"]["requirement"] == requirement_id + 1, diagnostic
        assert diagnostic["result_equivalence"]["inputs"] == [[255]], diagnostic
        assert old.read_bytes() == snapshot and not (root / "overbroad").exists()

        inverse = preserved | dict(domain=preserved["domain"] | {"direction": "restrict"})
        edit = dict(op="replace", id=requirement_id, node=requirement | dict(preserve_result_from=inverse))
        response, refusal = call(binary, old, "deliver", dict(revision=2, output="weakened", edits=[edit]))
        assert response["isError"], refusal
        assert refusal["diagnostics"][0]["code"] in (
            "result_equivalence_requirement_changed", "retained_requirement"), refusal
        assert old.read_bytes() == snapshot and not (root / "weakened").exists()

    return dict(widened=widened, reversed=narrowed, rejects_lost_language=rejected_language,
                rejects_changed_count=rejected_output, retained_release=dict(
                    requirement=requirement_id, protected=preserved["domain"],
                    artifact_sha256=receipt["artifact"]["sha256"], refused=["whole", "fault", "overbroad", "weakened"]))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-domain-") as root:
        print(json.dumps(test(args.mizume.resolve(), Path(root)), indent=2))
