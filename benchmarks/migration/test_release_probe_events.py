"""Validate event contracts with actual probes and the publication transaction."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.test_release_probe import compile_probe, initialized_executable
from benchmarks.recovery.literal_repair_replay import call


END = {"kind": "end"}
ERROR = {"kind": "error", "code": "conflict"}
ROW = {"kind": "value", "channel": "row", "value": -7}
CHANGES = {"kind": "value", "channel": "changes", "value": 1}
EVENTS = {
    "cases": {"empty": [END], "failed": [CHANGES, ROW, ERROR, END]},
    "views": {
        "all": {"mode": "stream"},
        "rows": {"mode": "stream", "channel": "row"},
        "collected": {"mode": "collect", "channel": "row"},
        "first": {"mode": "first", "channel": "row"},
    },
}
OBSERVED = {
    "all": {"empty": [END], "failed": [CHANGES, ROW, ERROR, END]},
    "rows": {"empty": [END], "failed": [ROW, ERROR, END]},
    "collected": {"empty": [], "failed": [ERROR]},
    "first": {"empty": [], "failed": [ROW]},
}


class ReleaseProbeEventsTests(TestCase):
    binary = ROOT / "target/release/mizume"

    def test_views_and_metrics_can_share_a_probe(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = initialized_executable(self.binary, root)
            result = self.deliver(root, graph, "complete", json.dumps(OBSERVED), EVENTS, metrics=True)
            response, report = result
            self.assertFalse(response["isError"], report)
            self.assertEqual(report["artifact"]["status"], "published")
            self.assertEqual(report["native_probe"]["checked_event_cases"], 8)
            self.assertEqual(report["native_probe"]["metrics"], {"scenarios": 2})

    def test_rejects_incomplete_duplicate_and_ill_formed_reports(self):
        invalid_policy = dict(EVENTS, cases={"failed": [ERROR, ROW, END]})
        cases = (
            ("bad_contract", json.dumps(OBSERVED), invalid_policy, "invalid_release_policy"),
            ("unanchored_follow", json.dumps(OBSERVED), dict(EVENTS, follow_exports=True), "invalid_release_policy"),
            ("unanchored_baseline", json.dumps(OBSERVED), dict(EVENTS, baseline={"file": "baseline.json"}),
             "invalid_release_policy"),
            ("missing_view", json.dumps({"rows": OBSERVED["rows"]}), EVENTS, "invalid_release_probe_events"),
            ("duplicate_view", '{"rows":{},"rows":{}}', EVENTS, "invalid_release_probe_events"),
            ("duplicate_case", json.dumps(OBSERVED).replace('"rows": {', '"rows": {"empty": [],', 1),
             EVENTS, "invalid_release_probe_events"),
            ("bad_value", json.dumps(OBSERVED).replace('"value": -7', '"value": "not_i64"', 1),
             EVENTS, "invalid_release_probe_events"),
            ("no_end", json.dumps(dict(OBSERVED, rows=dict(empty=[END], failed=[ROW, ERROR]))),
             EVENTS, "release_probe_event_mismatch"),
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = initialized_executable(self.binary, root)
            saved = graph.read_bytes()
            for name, observations, contract, code in cases:
                with self.subTest(name=name):
                    response, report = self.deliver(root, graph, name, observations, contract)
                    self.assertTrue(response["isError"], report)
                    diagnostic, = report["diagnostics"]
                    self.assertEqual(diagnostic["code"], code)
                    self.assertEqual(graph.read_bytes(), saved)
                    self.assertFalse((root / name).exists())
                    if name == "no_end":
                        self.assertEqual(diagnostic["release_probe_events"], dict(
                            view="rows", case="failed", index=2, expected=END, actual=None,
                        ))

    def deliver(self, root, graph, output, events, contract, *, metrics=False):
        metric_body = r'''
    FILE *metrics = fopen(argv[2], "wb");
    if (!metrics || fputs("{\"scenarios\":2}", metrics) == EOF || fclose(metrics)) return 11;
''' if metrics else ""
        source = f'''
#include <stdio.h>
int main(int argc, char **argv) {{
    if (argc != {4 if metrics else 3}) return 10;
{metric_body}
    FILE *report = fopen(argv[argc - 1], "wb");
    if (!report || fputs({json.dumps(events)}, report) == EOF || fclose(report)) return 12;
    return 0;
}}
'''
        probe = compile_probe(root, f"{output}-observer", source)
        policy = root / "approved.json"
        policy.write_text(json.dumps(dict(format=1, artifact="executable",
                                          native_probe=dict(probe, events=contract, metrics=metrics))))
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
            return call(self.binary, graph, "deliver", dict(revision=1, edits=[], output=output))
