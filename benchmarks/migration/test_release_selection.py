"""Check selection against an approved metric and the exact staged artifact."""

import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.test_release_probe import compile_probe
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call


class ReleaseSelectionTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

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
        function = edits.function("value", [argument], result)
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

    def deliver(self, factors, output="winner", *, metric="cost", direction="min", **args):
        candidates = [
            dict(name=f"candidate_{index}", edits=[dict(op="replace", id=self.factor,
                                                       node=dict(kind="i32", value=factor))])
            for index, factor in enumerate(factors)
        ]
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(self.policy)}):
            return call(self.binary, self.graph, "deliver", dict(
                revision=1, output=library_name(output), edits=[],
                selection=dict(metric=metric, direction=direction, candidates=candidates), **args))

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

    def test_maximization_can_select_a_later_candidate(self):
        reply, result = self.deliver((2, 2, 3), direction="max")
        self.assertFalse(reply["isError"], result)
        self.assertEqual(result["release_selection"]["selected"], "candidate_2")
        self.assertEqual(result["release_selection"]["value"], 15)
        self.assertEqual(self.log.read_text().splitlines(), ["10", "10", "15"])

    def test_a_policy_change_during_selection_prevents_publication(self):
        self.change_policy.touch()
        reply, result = self.deliver((2, 3))
        self.assertTrue(reply["isError"], result)
        self.assertEqual(result["diagnostics"][0]["code"], "release_policy_changed")
        self.assertEqual(self.graph.read_bytes(), self.original)
        self.assertFalse((self.root / library_name("winner")).exists())
