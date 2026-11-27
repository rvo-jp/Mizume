"""Check whether an explicit product contract permits release before a decision."""

import argparse
import ctypes
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call


TIERS = (0, 1, 2)
PENDING = -1
UNSUPPORTED = -2


def fee_function(graph, name, values):
    tier, = graph.parameters(["tier"])
    result = graph.node("let", name="fee", ty="i32", value=graph.integer(UNSUPPORTED))
    statements = [result]
    for index, value in zip(TIERS, values, strict=True):
        when_tier = graph.binary("equal", graph.read(tier), graph.integer(index))
        update = graph.node("set", binding=result, value=value)
        body = graph.node("block", statements=[update])
        otherwise = graph.node("block", statements=[])
        statements.append(graph.node("if", condition=when_tier, then_block=body, else_block=otherwise))
    return graph.node("function", name=name, params=[tier], returns="i32",
                      body=graph.node("block", statements=statements), result=graph.read(result))


def seed(binary, project):
    graph = GraphEdits()
    hole = graph.node("hole", ty="i32")
    decision = graph.function("approved_premium_fee", [], hole)
    premium = graph.node("call", function=decision, args=[])
    slots = [graph.integer(17), graph.integer(29), premium]
    public = fee_function(graph, "fee", slots)
    candidates = [fee_function(graph, name, [graph.integer(value) for value in values])
                  for name, values in (("policy_a", (17, 29, 31)),
                                       ("policy_b", (17, 29, 43)),
                                       ("regression", (17, 30, 43)))]
    graph.node("module", name="billing", functions=[public, decision, *candidates],
               exports=[public, *candidates])
    boundary = graph.node("c_export", symbol="fee", function=public, arity=1)
    for value, expected in ((0, 17), (1, 29), (-1, UNSUPPORTED), (3, UNSUPPORTED)):
        graph.node("requirement", statement=f"Preserve the fee contract for {value}",
                   retained=True, targets=[boundary], inputs=[value], expected_result=expected)
    graph.commit(binary, project)
    return candidates, hole, slots, decision


def observe_candidate(binary, project, candidate):
    cases = [dict(inputs=[tier], expected_result=0) for tier in TIERS]
    response, result = call(binary, project, "verify", dict(
        api_case=dict(target=candidate, revision=1, case=dict(all_of=cases))))
    assert not response["isError"] and result["status"] == "checked", result
    actual = {}
    for index, (tier, row) in enumerate(zip(TIERS, result["cases"], strict=True)):
        assert row["case_index"] == index and row["status"] in ("matches", "differs"), row
        actual[tier] = 0 if row["status"] == "matches" else row["actual_result"]
    return actual


def release_region(observed, deferrable):
    agreed, deferred = {}, {}
    for tier in TIERS:
        values = sorted({candidate[tier] for candidate in observed})
        if len(values) == 1:
            agreed[tier] = values[0]
        else:
            deferred[tier] = values
    blocked = sorted(set(deferred) - deferrable)
    return dict(agreed=agreed, deferred=deferred, blocked=blocked)


def replace_value(node, value):
    return dict(op="replace", id=node, node=dict(kind="i32", value=value))


def publish(binary, project, name, revision, edits, **approval):
    return call(binary, project, "deliver", dict(
        revision=revision, edits=edits, artifact="dylib", output=library_name(name), **approval))


def probe(project, name):
    library = ctypes.CDLL(str(project.parent / library_name(name)))
    library.fee.argtypes = (ctypes.c_int32,)
    library.fee.restype = ctypes.c_int32
    return {tier: library.fee(tier) for tier in (-2**31, -1, *TIERS, 3, 2**31 - 1)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-deferred-release-") as directory:
        directory = Path(directory).resolve()
        project = directory / "billing.spg.json"
        git(directory, "init", "--quiet")
        candidates, hole, slots, decision = seed(binary, project)
        unfinished = project.read_bytes()
        response, full = publish(binary, project, "full", 1, [])
        assert response["isError"] and full["diagnostics"][0]["code"] == "unfilled_hole", full
        assert not (directory / library_name("full")).exists()
        assert project.read_bytes() == unfinished

        first, second, faulty = [observe_candidate(binary, project, candidate) for candidate in candidates]
        region = release_region([first, second], {2})
        assert region == dict(agreed={0: 17, 1: 29}, deferred={2: [31, 43]}, blocked=[]), region
        mandatory = release_region([first, second], set())
        assert mandatory["blocked"] == [2], mandatory
        regression = release_region([first, faulty], {2})
        assert regression["blocked"] == [1], regression
        assert project.read_bytes() == unfinished

        # The experimental planner fills a public boundary whose tier branches the fixture supplied.
        pending = [replace_value(slots[tier], region["agreed"].get(tier, PENDING)) for tier in TIERS]
        broken = [replace_value(slots[1], faulty[1]) if edit["id"] == slots[1] else edit
                  for edit in pending]
        response, refused = publish(binary, project, "legacy_regression", 1, broken)
        assert response["isError"] and refused["diagnostics"][0]["code"] == "function_example_failed", refused
        assert project.read_bytes() == unfinished
        assert not (directory / library_name("legacy_regression")).exists()

        response, partial = publish(binary, project, "partial", 1, pending)
        assert not response["isError"] and partial["artifact"]["status"] == "published", partial
        assert json.loads(project.read_text())["nodes"][str(hole)]["kind"] == "hole"
        partial_values = probe(project, "partial")
        assert partial_values == {-2**31: -2, -1: -2, 0: 17, 1: 29, 2: -1, 3: -2, 2**31 - 1: -2}
        git(directory, "add", "--", project.name)
        git(directory, "commit", "--quiet", "-m", "Approve the scoped release")
        approved = git(directory, "rev-parse", "HEAD").stdout.strip()

        pending_project = project.read_bytes()
        resolve = dict(op="replace", id=slots[2], node=dict(kind="call", function=decision, args=[]))
        for value in region["deferred"][2]:
            edits = [replace_value(hole, value), resolve]
            response, preflight = publish(binary, project, f"check_{value}", partial["revision"], edits,
                                          dry_run=True, preserve_from=approved)
            assert not response["isError"], preflight
            assert project.read_bytes() == pending_project
            assert not (directory / library_name(f"check_{value}")).exists()

        chosen = 43
        finish = [replace_value(hole, chosen), resolve]
        response, final = publish(binary, project, "approved", partial["revision"], finish,
                                  preserve_from=approved)
        assert not response["isError"] and final["artifact"]["status"] == "published", final
        final_values = probe(project, "approved")
        assert final_values == (partial_values | {2: chosen}), final_values
        assert probe(project, "partial") == partial_values
        print(json.dumps(dict(full=full["diagnostics"][0]["code"], region=region,
                              mandatory_blocked=mandatory["blocked"], regression_blocked=regression["blocked"],
                              regression_publish=refused["diagnostics"][0]["code"],
                              preflight_options=region["deferred"][2],
                              partial=partial_values, approved=final_values), indent=2))


if __name__ == "__main__":
    main()
