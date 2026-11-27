"""Validate event contracts with actual probes and the publication transaction."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.concurrent_git import git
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

    def test_reuses_pinned_traces_and_validates_only_explicit_additions(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = initialized_executable(self.binary, root)
            git(root, "init", "--quiet")
            contract = root / "approved-events.json"
            contract.write_text(json.dumps(dict(events=EVENTS)))
            git(root, "add", "--", graph.name, contract.name)
            git(root, "commit", "--quiet", "-m", "Approve producer traces and public views")
            baseline = git(root, "rev-parse", "HEAD").stdout.strip()
            contract.write_text("The working copy is not the approved contract")
            pinned = dict(baseline=dict(file=contract.name))
            saved = graph.read_bytes()
            changed = dict(pinned, set_views={"first": {"mode": "first", "channel": "changes"}})
            materialized = dict(
                OBSERVED, first=dict(empty=[], failed=[CHANGES]),
                extra=dict(empty=[END], failed=[CHANGES, ROW, ERROR, END]),
            )
            for name, observed, policy, code in (
                ("unknown_file", OBSERVED, dict(baseline=dict(file="missing.json")),
                 "invalid_release_probe_baseline"),
                ("duplicate_case", OBSERVED, dict(pinned, add_cases={"empty": [END]}),
                 "release_probe_contract_changed"),
                ("invalid_case", OBSERVED, dict(pinned, add_cases={"new": [ERROR, ROW, END]}),
                 "invalid_release_policy"),
                ("missing_new_case", OBSERVED, dict(pinned, add_cases={"new": [END]}),
                 "invalid_release_probe_events"),
                ("unapproved_view", OBSERVED, changed, "release_probe_contract_changed"),
                ("surplus_approval", OBSERVED, dict(baseline=dict(file=contract.name, revise_views=["all"])),
                 "release_probe_contract_changed"),
                ("missing_new_view", OBSERVED, dict(pinned, set_views={"extra": {"mode": "stream"}}),
                 "invalid_release_probe_events"),
            ):
                with self.subTest(name=name):
                    response, report = self.deliver(root, graph, name, json.dumps(observed), policy,
                                                    preserve_from=baseline)
                    self.assertTrue(response["isError"], report)
                    self.assertEqual([item["code"] for item in report["diagnostics"]], [code])
                    self.assertEqual(graph.read_bytes(), saved)
                    self.assertFalse((root / name).exists())
            observed = {
                name: dict(cases, new=[END] if name in {"all", "rows", "extra"} else [])
                for name, cases in materialized.items()
            }
            amendment = dict(
                baseline=dict(file=contract.name, revise_views=["first"]),
                add_cases={"new": [END]},
                set_views={**changed["set_views"], "extra": {"mode": "stream"}},
            )
            response, report = self.deliver(root, graph, "amended", json.dumps(observed), amendment,
                                            preserve_from=baseline)
            self.assertFalse(response["isError"], report)
            self.assertEqual(report["artifact"]["status"], "published")
            self.assertEqual(report["native_probe"]["checked_event_cases"], 15)
            self.assertEqual(report["native_probe"]["revised_event_views"], ["first"])

    def deliver(self, root, graph, output, events, contract, *, metrics=False, preserve_from=None):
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
        settings = dict(format=1, artifact="executable", native_probe=dict(probe, events=contract, metrics=metrics))
        if preserve_from is not None:
            settings["preserve_from"] = preserve_from
        policy.write_text(json.dumps(settings))
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
            return call(self.binary, graph, "deliver", dict(revision=1, edits=[], output=output))
