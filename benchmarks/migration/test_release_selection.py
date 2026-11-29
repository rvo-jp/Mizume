"""Check selection using approved observations and the exact staged artifact."""

import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.compatibility.zlib.zlib_count_workflow import checkpoint
from benchmarks.migration.retained_preflight import confirmation, project
from benchmarks.support import GraphEdits, call, compile_probe, commit, git, regression_binary
from benchmarks.native.native_format import library_name


class ReleaseSelectionTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.graph = self.root / "product.spg.json"
        self.log = self.root / "probe-events"
        self.policy = self.root / "host.json"
        self.change_policy = self.root / "change-policy"
        edits = GraphEdits()
        argument, = edits.parameters(["input"])
        self.factor = edits.integer(2)
        result = edits.binary("multiply", edits.read(argument), self.factor)
        self.gain = edits.integer(0)
        extra = edits.binary("multiply", edits.read(argument), self.gain)
        function = edits.function("value", [argument], edits.binary("add", result, extra))
        self.function = function
        edits.node("module", name="api", functions=[function], exports=[function])
        boundary = edits.node("c_export", symbol="value", function=function, arity=1)
        edits.node("requirement", statement="Keep zero", retained=True,
                   targets=[boundary], inputs=[0], expected_result=0)
        edits.commit(self.binary, self.graph)
        self.original = self.graph.read_bytes()
        probe = compile_probe(self.root, "rank", f"""
#include <dlfcn.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
int main(int argc, char **argv) {{
    if (argc != 3) return 10;
    void *image = dlopen(argv[1], RTLD_LOCAL | RTLD_NOW);
    if (!image) return 11;
    int32_t (*value)(int32_t) = (int32_t (*)(int32_t))dlsym(image, "value");
    if (!value) return 12;
    int score = value(5);
    FILE *trace = fopen({json.dumps(str(self.log))}, "ab");
    if (!trace || fprintf(trace, "%d\\n", score) < 0 || fclose(trace)) return 13;
    if (score == 35) raise(SIGTERM);
    FILE *change = fopen({json.dumps(str(self.change_policy))}, "rb");
    if (score == 15 && change) {{
        FILE *approval = fopen({json.dumps(str(self.policy))}, "ab");
        if (!approval || fputc(10, approval) == EOF || fclose(approval)) return 16;
    }}
    if (change && fclose(change)) return 17;
    FILE *record = fopen(argv[2], "wb");
    if (!record) return 14;
    const char *metric = score == 30 ? "unrelated" : "cost";
    if (fprintf(record, "{{\\"%s\\":%d}}\\n", metric, score) < 0 || fclose(record) || dlclose(image))
        return 15;
    return score >= 20 && score < 30 ? 19 : 0;
}}
""")
        self.policy.write_text(json.dumps(dict(format=1, artifact="dylib", native_probe=dict(probe, metrics=True))))

    def proposal(self, factors, output="winner", *, metric="cost", direction=None, edits=(), **args):
        candidates = [
            dict(name=f"candidate_{index}", edits=[dict(op="replace", id=self.factor,
                                                       node=dict(kind="i32", value=factor))])
            for index, factor in enumerate(factors)
        ]
        selection = dict(candidates=candidates)
        if metric is not None:
            selection["metric"] = metric
        if direction is not None:
            selection["direction"] = direction
        return dict(revision=1, output=library_name(output), edits=list(edits), selection=selection, **args)

    def deliver(self, factors, *args, **kwargs):
        proposal = self.proposal(factors, *args, **kwargs)
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(self.policy)}):
            return call(self.binary, self.graph, "deliver", proposal)

    def test_unique_winner_reuses_the_artifact_and_does_not_probe_again(self):
        response, selected = self.deliver((3, 1, 4), receipt="summary")
        self.assertFalse(response["isError"], selected)
        comparison = selected["release_selection"]
        self.assertEqual(comparison["selected"], "candidate_1")
        self.assertEqual(comparison["value"], 5)
        self.assertEqual([row["status"] for row in comparison["candidates"]], ["passed", "passed", "rejected"])
        self.assertEqual(self.log.read_text().splitlines(), ["15", "5", "20"])
        self.assertEqual(selected["revision"], 2)
        self.assertEqual(selected["verified_requirements_count"], 1)
        output = self.root / library_name("winner")
        self.assertEqual(selected["artifact"]["sha256"], sha256(output.read_bytes()).hexdigest())
        self.assertEqual(selected["native_probe"]["artifact_sha256"], selected["artifact"]["sha256"])
        image = ctypes.CDLL(str(output))
        image.value.argtypes = (ctypes.c_int32,)
        image.value.restype = ctypes.c_int32
        self.assertEqual(image.value(5), 5)
        self.assertEqual(json.loads(self.graph.read_text())["nodes"][str(self.factor)]["value"], 1)

    def test_retained_winner_binds_the_whole_comparison_and_skips_a_second_probe(self):
        proposal = self.proposal((3, 1, 4), dry_run=True, retain_preflight=True, receipt="summary")
        destination = self.root / proposal["output"]
        with project(self.binary, self.graph, self.policy) as exchange:
            exchange(proposal, code="preflight_retention_unavailable")
            self.assertFalse(self.log.exists())
            policy = json.loads(self.policy.read_text())
            policy["native_probe"]["retain_preflight"] = True
            self.policy.write_text(json.dumps(policy))
            first, _ = exchange(proposal)
            self.assertTrue(first["retained_preflight"])
            self.assertEqual(first["candidate_revision"], 2)
            self.assertEqual(first["revision"], 1)
            self.assertEqual(first["release_selection"]["selected"], "candidate_1")

            # The extra edit in the other candidate changes the input plan.
            # The selected artifact, metrics and candidate names are the same.
            proposal["selection"]["candidates"][0]["edits"].append(dict(
                op="replace", id=self.gain, node=dict(kind="i32", value=0)))
            second, _ = exchange(proposal)
            self.assertEqual(second["release_selection"], first["release_selection"])
            self.assertEqual(second["artifact"], first["artifact"])
            self.assertNotEqual(second["preflight_sha256"], first["preflight_sha256"])
            exchange(confirmation(first), code="preflight_not_retained")
            self.assertEqual(self.graph.read_bytes(), self.original)
            self.assertFalse(destination.exists())
            Path(policy["native_probe"]["executable"]).unlink()
            accepted, _ = exchange(confirmation(second))

        self.assertEqual(self.log.read_text().splitlines(), ["15", "5", "20"] * 2)
        self.assertEqual(accepted["revision"], 2)
        self.assertEqual(accepted["verified_requirements_count"], 1)
        self.assertEqual(accepted["release_selection"], second["release_selection"])
        self.assertEqual(accepted["artifact"]["status"], "published")
        self.assertEqual(accepted["artifact"]["sha256"], sha256(destination.read_bytes()).hexdigest())
        published = ctypes.CDLL(str(destination))
        published.value.argtypes = (ctypes.c_int32,)
        published.value.restype = ctypes.c_int32
        self.assertEqual(published.value(5), 5)

    def test_refusals_keep_the_saved_graph_and_do_not_publish(self):
        cases = (
            ((2, 2), "release_selection_tied"),
            ((4, 5), "release_selection_rejected"),
            ((2, 6), "release_selection_metric_missing"),
            ((2, 7), "release_probe_failed"),
        )
        for factors, expected in cases:
            with self.subTest(expected=expected):
                reply, output = self.deliver(factors)
                self.assertTrue(reply["isError"], output)
                self.assertEqual(output["diagnostics"][0]["code"], expected)
                self.assertEqual(self.graph.read_bytes(), self.original)
                self.assertFalse((self.root / library_name("winner")).exists())

    def check_observations(self, *, metrics=True):
        git(self.root, "init", "--quiet")
        contract = self.root / "approved-partitions.json"
        contract.write_text(json.dumps(dict(format=1, views=["chunks"],
                                            cases=dict(query=dict(start=0, end=1, ticks_per_second=1)))))
        git(self.root, "add", "--", contract.name)
        base = checkpoint(self.graph, "Approve the observed release behavior")

        def trace(value):
            return [dict(kind="value", channel="matches", value=value), dict(kind="end")]

        passed = {"first": {"query": trace(7)}, "last": {"query": trace(7)}}
        event_mismatch = dict(passed, first={"query": trace(8)})
        missing_case = dict(event_mismatch, last={})
        end = {"chunks": {"query": [dict(start=0, ticks=1, microseconds=1_000_000)]}}
        data = {name: json.dumps(json.dumps(value)) for name, value in
                (("passed", passed), ("mismatch", event_mismatch), ("missing", missing_case),
                 ("end", end), ("short", {"chunks": {"query": []}}), ("invalid", {"chunks": {}}))}
        metric_program = """
    FILE *metric = fopen(argv[2], "wb");
    if (!metric || fprintf(metric, "{\\"cost\\":%d}", 100-score) < 0 || fclose(metric))
        return 13;
""" if metrics else ""
        events_arg = 3 if metrics else 2
        probe = compile_probe(self.root, "observations", f"""
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>

static int emit(const char *name, const char *text) {{
    FILE *file = fopen(name, "wb");
    return file && fputs(text, file) >= 0 && fclose(file) == 0;
}}

int main(int argc, char **argv) {{
    if (argc != {events_arg + 2}) return 10;
    void *image = dlopen(argv[1], RTLD_LOCAL | RTLD_NOW);
    if (!image) return 11;
    int32_t (*value)(int32_t) = (int32_t (*)(int32_t))dlsym(image, "value");
    if (!value) return 12;
    int score = value(5);
    if (score == 35) return 19;
    {metric_program}
    const char *events = score == 30 ? {data["missing"]}
                       : score >= 20 ? {data["mismatch"]} : {data["passed"]};
    const char *partitions = score == 25 ? {data["invalid"]}
                           : score == 20 ? {data["short"]} : {data["end"]};
    return emit(argv[{events_arg}], events) && emit(argv[{events_arg + 1}], partitions) ? 0 : 14;
}}
""")
        self.policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=base,
                                              native_probe=dict(probe, metrics=metrics, partitions_from=contract.name,
                                                                events=dict(views={
                                                                    "first": {"mode": "stream"},
                                                                    "last": {"mode": "stream"},
                                                                }, cases={"query": trace(7)})))))

    def test_complete_observation_failures_exclude_only_the_failing_candidate(self):
        self.check_observations()
        reply, result = self.deliver((2, 3, 4))
        self.assertFalse(reply["isError"], result)
        self.assertEqual(result["artifact"]["status"], "published")
        comparison = result["release_selection"]
        self.assertEqual(comparison["selected"], "candidate_1")
        self.assertEqual(comparison["value"], 85)
        rejected = comparison["candidates"][2]
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["metrics"]["cost"], 80)
        self.assertEqual([issue["code"] for issue in rejected["diagnostics"]],
                         ["release_probe_event_mismatch", "release_probe_partition_mismatch"])
        self.assertEqual(rejected["diagnostics"][0]["release_probe_events"]["view"], "first")
        self.assertEqual(rejected["diagnostics"][1]["release_probe_partitions"]["reason"], "incomplete")

    def test_observed_rejections_and_malformed_evidence_preserve_the_saved_release(self):
        self.check_observations()
        for factors, expected in (((4, 4), "release_selection_rejected"),
                                  ((2, 5), "invalid_release_probe_partitions"),
                                  ((2, 6), "invalid_release_probe_events")):
            with self.subTest(factors=factors):
                reply, result = self.deliver(factors)
                self.assertTrue(reply["isError"], result)
                self.assertIn(expected, [issue["code"] for issue in result["diagnostics"]])
                if expected == "release_selection_rejected":
                    failed, = result["diagnostics"]
                    trials = failed["release_selection"]["candidates"]
                    self.assertEqual([row["status"] for row in trials], ["rejected", "rejected"])
                    self.assertTrue(all(row["diagnostics"][0]["release_probe_events"] for row in trials))
                self.assertEqual(self.graph.read_bytes(), self.original)
                self.assertFalse((self.root / library_name("winner")).exists())

    def test_only_observed_pass_is_published_with_the_shared_edits(self):
        self.check_observations(metrics=False)
        gain = dict(op="replace", id=self.gain, node=dict(kind="i32", value=1))
        reply, result = self.deliver((2, 3), metric=None, edits=[gain])
        self.assertFalse(reply["isError"], result)
        self.assertEqual(result["revision"], 2)
        comparison = result["release_selection"]
        self.assertEqual(comparison["selected"], "candidate_0")
        self.assertNotIn("metric", comparison)
        self.assertNotIn("value", comparison)
        self.assertEqual([row["status"] for row in comparison["candidates"]], ["passed", "rejected"])
        self.assertEqual([issue["code"] for issue in comparison["candidates"][1]["diagnostics"]],
                         ["release_probe_event_mismatch", "release_probe_partition_mismatch"])
        output = self.root / library_name("winner")
        self.assertEqual(result["native_probe"]["artifact_sha256"], sha256(output.read_bytes()).hexdigest())
        self.assertEqual(json.loads(self.graph.read_text())["nodes"][str(self.gain)]["value"], 1)

    def test_observations_without_a_metric_refuse_ambiguity_and_incomplete_evidence(self):
        self.check_observations(metrics=False)
        cases = (
            ((2, 3), {}, "release_selection_tied"),
            ((4, 4), {}, "release_selection_rejected"),
            ((2, 5), {}, "invalid_release_probe_partitions"),
            ((2, 6), {}, "invalid_release_probe_events"),
            ((2, 7), {}, "release_probe_failed"),
            ((2, 3), {"direction": "max"}, "invalid_release_selection"),
        )
        for factors, args, expected in cases:
            with self.subTest(expected=expected):
                reply, result = self.deliver(factors, metric=None, **args)
                self.assertTrue(reply["isError"], result)
                self.assertIn(expected, [issue["code"] for issue in result["diagnostics"]])
                self.assertEqual(self.graph.read_bytes(), self.original)
                self.assertFalse((self.root / library_name("winner")).exists())

    def test_invalid_shared_edits_stop_before_probing(self):
        missing = dict(op="replace", id=999, node=dict(kind="i32", value=1))
        reply, result = self.deliver((2, 3), edits=[missing])
        self.assertTrue(reply["isError"], result)
        issue, = result["diagnostics"]
        self.assertEqual(issue["edit"], 0)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.graph.read_bytes(), self.original)
        self.assertFalse((self.root / library_name("winner")).exists())

    def test_observation_selection_requires_an_observation_contract(self):
        reply, result = self.deliver((2, 3), metric=None)
        self.assertTrue(reply["isError"], result)
        self.assertEqual(result["diagnostics"][0]["code"], "invalid_release_selection")
        self.assertFalse(self.log.exists())
        self.assertEqual(self.graph.read_bytes(), self.original)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_host_plan_selects_by_proven_results_and_stops_on_unknown_evidence(self):
        git(self.root, "init", "--quiet")
        reference = commit(self.root, "Approve the original function")
        retained = dict(op="insert", node=dict(kind="requirement", statement="Preserve all results",
                        retained=True, targets=[self.function], preserve_result_from=reference))
        response, stored = call(self.binary, self.graph, "apply", dict(revision=1, edits=[retained]))
        self.assertFalse(response["isError"], stored)
        requirement = stored["inserted"][0]["id"]
        plan = commit(self.root, "Approve the result condition and native example")
        policy = dict(format=1, artifact="dylib", plan_from=plan)
        self.policy.write_text(json.dumps(policy))
        original = self.graph.read_bytes()
        request = dict(self.proposal((2, 3), metric=None), revision=2)
        output = self.root / request["output"]
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(self.policy)}):
            with patch.dict(os.environ, {"MIZUME_Z3": str(self.root / "missing-solver")}):
                response, result = call(self.binary, self.graph, "deliver", request)
            self.assertTrue(response["isError"], result)
            failure, = result["diagnostics"]
            self.assertEqual(failure["code"], "result_equivalence_unresolved")
            self.assertEqual(self.graph.read_bytes(), original)
            self.assertFalse(output.exists())
            self.assertFalse(self.log.exists())

            for factors, expected in (((2, 2), "release_selection_tied"),
                                      ((3, 4), "release_selection_rejected")):
                with self.subTest(expected=expected):
                    alternatives = dict(self.proposal(factors, metric=None), revision=2)
                    response, result = call(self.binary, self.graph, "deliver", alternatives)
                    self.assertTrue(response["isError"], result)
                    self.assertEqual(result["diagnostics"][0]["code"], expected)
                    self.assertEqual(self.graph.read_bytes(), original)
                    self.assertFalse(output.exists())

            response, result = call(self.binary, self.graph, "deliver", dict(request, receipt="summary"))
        self.assertFalse(response["isError"], result)
        comparison = result["release_selection"]
        accepted, rejected = comparison["candidates"]
        self.assertEqual(comparison["selected"], "candidate_0")
        self.assertEqual(accepted["status"], "passed")
        self.assertEqual(rejected["status"], "rejected")
        failure, = rejected["diagnostics"]
        self.assertEqual(failure["node"], requirement)
        self.assertEqual(failure["code"], "result_equivalence_failed")
        self.assertEqual(result["planned_requirements"]["satisfied"], 2)
        self.assertEqual(result["verified_requirements_count"], 1)
        self.assertEqual(result["verified_result_equivalence_count"], 1)
        self.assertNotIn("verified_requirements", result)
        self.assertNotIn("verified_result_equivalence", result)
        self.assertEqual(result["artifact"]["sha256"], sha256(output.read_bytes()).hexdigest())
        image = ctypes.CDLL(str(output))
        image.value.argtypes = (ctypes.c_int32,)
        image.value.restype = ctypes.c_int32
        self.assertEqual(image.value(5), 10)
        self.assertFalse(self.log.exists())

    def test_maximization_can_select_a_later_candidate(self):
        reply, result = self.deliver((2, 2, 3), direction="max")
        self.assertFalse(reply["isError"], result)
        self.assertEqual(result["release_selection"]["selected"], "candidate_2")
        self.assertEqual(result["release_selection"]["value"], 15)
        self.assertEqual(self.log.read_text().splitlines(), ["10", "10", "15"])

    def test_a_policy_change_during_verification_prevents_publication(self):
        self.change_policy.touch()
        output = library_name("winner")
        edit = dict(op="replace", id=self.factor, node=dict(kind="i32", value=3))
        for mode in ("selection", "preflight", "delivery"):
            with self.subTest(mode=mode):
                if mode == "selection":
                    reply, result = self.deliver((2, 3))
                else:
                    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(self.policy)}):
                        reply, result = call(self.binary, self.graph, "deliver", dict(
                            revision=1, output=output, edits=[edit], dry_run=(mode == "preflight")))
                self.assertTrue(reply["isError"], result)
                self.assertEqual(result["diagnostics"][0]["code"], "release_policy_changed")
                self.assertEqual(self.graph.read_bytes(), self.original)
                self.assertFalse((self.root / output).exists())
