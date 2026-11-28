"""Validate event contracts with actual probes and the publication transaction."""

from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.migration.retained_preflight import confirmation, project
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
            self.assertNotIn("event_contract", report["native_probe"])

    def test_retained_probe_exports_the_contract_only_on_publication(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = initialized_executable(self.binary, root)
            saved = graph.read_bytes()
            marker = root / "probe-invocations"
            observer = compile_probe(root, "observer", f"""
#include <stdio.h>
int main(int argc, char **argv) {{
    if (argc != 3) return 10;
    FILE *run = fopen({json.dumps(str(marker))}, "ab");
    if (!run || fputc('1', run) == EOF || fclose(run)) return 11;
    FILE *report = fopen(argv[2], "wb");
    if (!report || fputs({json.dumps(json.dumps(OBSERVED))}, report) == EOF || fclose(report)) return 12;
    return 0;
}}
""")
            policy = root / "policy.json"
            probe = dict(observer, events=EVENTS, export_event_contract=True)
            fields = dict(format=1, artifact="executable", native_probe=probe)
            policy.write_text(json.dumps(fields))
            destination = root / "verified"
            proposal = dict(revision=1, edits=[], output=destination.name, dry_run=True,
                            retain_preflight=True)
            with project(self.binary, graph, policy) as exchange:
                exchange(proposal, code="preflight_retention_unavailable")
                self.assertFalse(marker.exists())
                probe["retain_preflight"] = True
                approved = json.dumps(fields)
                policy.write_text(approved)
                preview, _ = exchange(proposal)
                self.assertTrue(preview["retained_preflight"])
                self.assertEqual(preview["native_probe"]["checked_event_cases"], 8)
                self.assertNotIn("event_contract", preview["native_probe"])
                self.assertEqual(graph.read_bytes(), saved)
                self.assertFalse(destination.exists())

                policy.write_text(approved + "\n")
                exchange(confirmation(preview), code="release_policy_changed")
                self.assertFalse(destination.exists())
                policy.write_text(approved)
                Path(observer["executable"]).unlink()
                accepted, _ = exchange(confirmation(preview))
                exchange(confirmation(preview), code="preflight_not_retained")
            self.assertEqual(marker.read_bytes(), b"1")
            self.assertEqual(graph.read_bytes(), saved)
            self.assertEqual(accepted["artifact"]["status"], "published")
            native = accepted["native_probe"]
            contract = native.pop("event_contract")
            self.assertEqual(native, preview["native_probe"])
            self.assertEqual(contract["events"], dict(EVENTS, follow_exports=False))
            self.assertEqual(native["artifact_sha256"], sha256(destination.read_bytes()).hexdigest())
            self.assertEqual(run([destination], check=False, timeout=5).returncode, 17)

    def test_rejects_incomplete_duplicate_and_ill_formed_reports(self):
        invalid_policy = dict(EVENTS, cases={"failed": [ERROR, ROW, END]})
        cases = (
            ("bad_contract", json.dumps(OBSERVED), invalid_policy, "invalid_release_policy"),
            ("unanchored_follow", json.dumps(OBSERVED), dict(EVENTS, follow_exports=True), "invalid_release_policy"),
            ("unanchored_baseline", json.dumps(OBSERVED), dict(EVENTS, baseline={"file": "baseline.json"}),
             "invalid_release_policy"),
            ("missing_contract_export", json.dumps(OBSERVED), None, "invalid_release_policy"),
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
                    response, report = self.deliver(root, graph, name, observations, contract,
                                                    export_contract=contract is None)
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
            function, = ((int(key), node) for key, node in json.loads(saved)["nodes"].items()
                         if node["kind"] == "function")
            id_, node = function
            edit = dict(op="replace", id=id_, node=dict(node, name="renamed_report"))
            response, preview = self.deliver(root, graph, "preview", json.dumps(observed), amendment,
                                             preserve_from=baseline, edits=[edit], dry_run=True, export_contract=True)
            self.assertFalse(response["isError"], preview)
            self.assertEqual(preview["artifact"]["status"], "verified")
            self.assertNotIn("event_contract", preview["native_probe"])
            self.assertEqual(graph.read_bytes(), saved)

            response, report = self.deliver(root, graph, "amended", json.dumps(observed), amendment,
                                            preserve_from=baseline, edits=[edit], export_contract=True)
            self.assertFalse(response["isError"], report)
            self.assertEqual(report["artifact"]["status"], "published")
            self.assertEqual(report["native_probe"]["checked_event_cases"], 15)
            self.assertEqual(report["native_probe"]["revised_event_views"], ["first"])
            contract_export = report["native_probe"]["event_contract"]
            self.assertEqual(set(contract_export), {"events", "graph_sha256"})
            self.assertRegex(contract_export["graph_sha256"], r"^[0-9a-f]{64}$")
            self.assertEqual(contract_export["events"], dict(
                cases=dict(EVENTS["cases"], **amendment["add_cases"]),
                views={**EVENTS["views"], **amendment["set_views"]}, follow_exports=False,
            ))
            self.assertEqual(report["revision"], 2)

            def approve_files(message, *names):
                git(root, "add", "--", *names)
                git(root, "commit", "--quiet", "-m", message)
                return git(root, "rev-parse", "HEAD").stdout.strip()

            contract.write_text(json.dumps(contract_export, separators=(",", ":")))
            mismatched = approve_files("Pair the new event contract with the old graph", contract.name)
            response, report = self.deliver(root, graph, "wrong_graph", json.dumps(observed), pinned,
                                            preserve_from=mismatched)
            self.assertTrue(response["isError"], report)
            diagnostic, = report["diagnostics"]
            self.assertEqual(diagnostic["code"], "invalid_release_probe_baseline")
            self.assertIn("different graph", diagnostic["message"])
            self.assertFalse((root / "wrong_graph").exists())
            self.assertNotIn("native_probe", report)
            self.assertEqual(json.loads(graph.read_text())["revision"], 2)

            approved = approve_files("Approve the graph verified with this event contract", graph.name)
            response, report = self.deliver(root, graph, "replayed", json.dumps(observed), pinned,
                                            preserve_from=approved, export_contract=True)
            self.assertFalse(response["isError"], report)
            self.assertEqual(report["native_probe"]["checked_event_cases"], 15)
            self.assertEqual(report["native_probe"]["event_contract"], contract_export)

    def test_contract_export_obeys_the_approval_size_limit(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = initialized_executable(self.binary, root)
            git(root, "init", "--quiet")
            contract = root / "approved-events.json"
            trace = [ROW, CHANGES, END]
            old = dict(cases={f"old_{i}": trace for i in range(100)}, views={"all": {"mode": "stream"}})
            contract.write_text(json.dumps(dict(events=old), separators=(",", ":")))
            git(root, "add", "--", graph.name, contract.name)
            git(root, "commit", "--quiet", "-m", "Approve the first set of cases")
            baseline = git(root, "rev-parse", "HEAD").stdout.strip()
            amendment = dict(baseline=dict(file=contract.name), add_cases={f"new_{i}": trace for i in range(100)})
            saved = graph.read_bytes()
            response, report = self.deliver(root, graph, "oversized", "{}", amendment,
                                            preserve_from=baseline, export_contract=True)
            self.assertTrue(response["isError"], report)
            diagnostic, = report["diagnostics"]
            self.assertEqual(diagnostic["code"], "invalid_release_event_contract_export")
            self.assertEqual(graph.read_bytes(), saved)
            self.assertFalse((root / "oversized").exists())

    def test_approved_case_inputs_are_delivered_and_preserved(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = initialized_executable(self.binary, root)
            git(root, "init", "--quiet")
            original = dict(input={"needle": -(2**63), "query": "old", "strict": True}, trace=[ROW, END])
            added = dict(input={"needle": 2**63 - 1, "query": "new", "strict": False}, trace=[END])
            contract = dict(cases={"original": original}, views={"all": {"mode": "stream"}})
            approved = root / "case-inputs.json"
            approved.write_text(json.dumps(dict(events=contract)))
            git(root, "add", "--", graph.name, approved.name)
            git(root, "commit", "--quiet", "-m", "Approve the first input and expected trace")
            reference = git(root, "rev-parse", "HEAD").stdout.strip()
            saved = graph.read_bytes()
            baseline = dict(file=approved.name)
            extended = dict(baseline=baseline, add_cases={"added": added})
            inputs = {"original": original["input"], "added": added["input"]}
            observed = {"all": {"original": original["trace"], "added": added["trace"]}}
            drift = dict(original, input=dict(original["input"], query="unapproved"))
            for name, events, policy, mutate, code in (
                ("changed_input", observed, dict(contract, cases={"original": drift}, baseline=baseline),
                 False, "release_probe_contract_changed"),
                ("mixed_mode", observed, dict(baseline=baseline, add_cases={"added": [END]}),
                 False, "release_probe_contract_changed"),
                ("mutated_file", observed, extended, True, "release_probe_inputs_changed"),
                ("unobserved_input", {"all": {"original": original["trace"]}}, extended,
                 False, "invalid_release_probe_events"),
            ):
                with self.subTest(name=name):
                    response, report = self.deliver(root, graph, name, json.dumps(events), policy,
                                                    preserve_from=reference, expected_inputs=inputs,
                                                    mutate_inputs=mutate, export_contract=True)
                    self.assertTrue(response["isError"], report)
                    self.assertEqual([row["code"] for row in report["diagnostics"]], [code])
                    self.assertNotIn("native_probe", report)
                    self.assertFalse((root / name).exists())
                    self.assertEqual(graph.read_bytes(), saved)
            response, report = self.deliver(root, graph, "parameterized", json.dumps(observed), extended,
                                            preserve_from=reference, expected_inputs=inputs, export_contract=True)
            self.assertFalse(response["isError"], report)
            self.assertEqual(report["native_probe"]["checked_event_cases"], 2)
            self.assertEqual(report["native_probe"]["event_contract"]["events"]["cases"],
                             {"original": original, "added": added})

    def test_checks_post_state_for_each_view_and_preserves_its_selection(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = initialized_executable(self.binary, root)
            git(root, "init", "--quiet")
            case = dict(input={"batch": "insert"}, trace=[ROW, END], state={"full": [1, 4], "first": [1]})
            views = dict(all=dict(mode="stream", state="full"), first=dict(mode="first", state="first"))
            contract = dict(cases={"insert": case}, views=views)
            file = root / "durable.json"
            file.write_text(json.dumps(dict(events=contract)))
            git(root, "add", "--", graph.name, file.name)
            git(root, "commit", "--quiet", "-m", "Approve full and partial post-state")
            reference = git(root, "rev-parse", "HEAD").stdout.strip()
            pinned = dict(baseline=dict(file=file.name))
            inputs = {"insert": case["input"]}
            saved = graph.read_bytes()
            complete = {"insert": dict(trace=[ROW, END], state=[1, 4])}
            first = {"insert": dict(trace=[ROW], state=[1])}
            missing_write = {"insert": dict(trace=[ROW, END], state=[1])}
            select_first_state = dict(views["all"], state="first")
            for name, events, policy, code in (
                ("missing_write", dict(all=missing_write, first=first), pinned, "release_probe_event_mismatch"),
                ("missing_state", dict(all=missing_write, first={"insert": [ROW]}), pinned,
                 "invalid_release_probe_events"),
                ("unknown_group", dict(all=complete, first=first), dict(
                    pinned, set_views={"all": dict(views["all"], state="invalid")}), "release_probe_contract_changed"),
                ("unapproved_group_change", dict(all=missing_write, first=first), dict(
                    pinned, set_views={"all": select_first_state}), "release_probe_contract_changed"),
            ):
                with self.subTest(name=name):
                    response, report = self.deliver(root, graph, name, json.dumps(events), policy,
                                                    preserve_from=reference, expected_inputs=inputs)
                    self.assertTrue(response["isError"], report)
                    diagnostic, = report["diagnostics"]
                    self.assertEqual(diagnostic["code"], code)
                    self.assertFalse((root / name).exists())
                    self.assertEqual(graph.read_bytes(), saved)
                    if name == "missing_write":
                        self.assertEqual(diagnostic["release_probe_events"],
                                         dict(view="all", case="insert", index=1, state="full", expected=4, actual=None))

            policy = dict(baseline=dict(file=file.name, revise_views=["all"]), set_views={"all": select_first_state})
            response, report = self.deliver(root, graph, "approved_group_change",
                                            json.dumps(dict(all=missing_write, first=first)), policy,
                                            preserve_from=reference, expected_inputs=inputs, export_contract=True)
            self.assertFalse(response["isError"], report)
            self.assertEqual(report["native_probe"]["checked_event_cases"], 2)
            self.assertEqual(report["native_probe"]["revised_event_views"], ["all"])
            exported = report["native_probe"]["event_contract"]["events"]
            self.assertEqual(exported["views"]["all"], select_first_state)
            self.assertEqual(exported["cases"]["insert"], case)

    def test_adds_checked_state_without_replacing_approved_cases(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = initialized_executable(self.binary, root)
            git(root, "init", "--quiet")
            case = dict(input={"batch": "work"}, trace=[ROW, END], state={"original": [1]})
            cases = {"present": case, "empty": dict(input={"batch": ""}, trace=[END], state={"original": []})}
            views = {"all": dict(mode="stream", state="original"), "state": dict(mode="stream")}
            contract = dict(cases=cases, views=views)
            file = root / "approved-state.json"
            file.write_text(json.dumps(dict(events=contract)))
            git(root, "add", "--", graph.name, file.name)
            git(root, "commit", "--quiet", "-m", "Approve inputs, results and one state view")
            reference = git(root, "rev-parse", "HEAD").stdout.strip()
            saved = graph.read_bytes()
            inputs = {name: spec["input"] for name, spec in cases.items()}
            states = {"present": {"saved": [4]}, "empty": {"saved": []}}
            state_view = {"state": dict(mode="stream", state="saved")}
            base = dict(file=file.name)
            revision = dict(base, revise_views=["state"])
            delta = dict(baseline=revision, add_states=states, set_views=state_view)
            report = {
                "all": {name: dict(trace=spec["trace"], state=spec["state"]["original"]) for name, spec in cases.items()},
                "state": {name: dict(trace=spec["trace"], state=states[name]["saved"]) for name, spec in cases.items()},
            }
            changed = dict(cases, present=dict(case, state={"original": [99], "saved": [4]}))
            changed["empty"] = dict(cases["empty"], state={"original": [], "saved": []})
            for name, proposed in (
                ("unknown_case", dict(delta, add_states=dict(states, unknown={"saved": []}))),
                ("replacement", dict(delta, add_states=dict(states, present={"original": [1], "saved": [4]}))),
                ("unused_group", dict(delta, add_states=dict(states, present={"saved": [4], "unused": [2]}))),
                ("incomplete_groups", dict(delta, add_states={"present": {"saved": [4]}})),
                ("unapproved_view", dict(delta, baseline=base)),
                ("rewritten_state", dict(baseline=revision, cases=changed, views=dict(views, **state_view))),
            ):
                with self.subTest(name=name):
                    response, inspected = self.deliver(root, graph, name, json.dumps(report), proposed,
                                                       preserve_from=reference, expected_inputs=inputs)
                    self.assertTrue(response["isError"], inspected)
                    self.assertEqual(inspected["diagnostics"][0]["code"], "release_probe_contract_changed")
                    self.assertEqual(graph.read_bytes(), saved)
                    self.assertFalse((root / name).exists())

            response, inspected = self.deliver(root, graph, "observed_without_condition", json.dumps(report),
                                               dict(baseline=base), preserve_from=reference, expected_inputs=inputs)
            self.assertFalse(response["isError"], inspected)
            response, inspected = self.deliver(root, graph, "added_checked_states", json.dumps(report), delta,
                                               preserve_from=reference, expected_inputs=inputs, export_contract=True)
            self.assertFalse(response["isError"], inspected)
            self.assertEqual(inspected["native_probe"]["checked_event_cases"], 4)
            self.assertEqual(inspected["native_probe"]["revised_event_views"], ["state"])
            exported = inspected["native_probe"]["event_contract"]["events"]
            for name, original in cases.items():
                self.assertEqual(exported["cases"][name], dict(original, state={**original["state"], **states[name]}))

    def test_only_approved_state_cells_are_revised(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = initialized_executable(self.binary, root)
            git(root, "init", "--quiet")
            inputs = {"present": {"batch": "write"}, "empty": {"batch": ""}}
            cases = {
                "present": dict(input=inputs["present"], trace=[ROW, END],
                                state={"saved": [1], "other": [2], "unused": []}),
                "empty": dict(input=inputs["empty"], trace=[END],
                              state={"saved": [], "other": [], "unused": []}),
            }
            views = {"saved": dict(mode="stream", state="saved"), "other": dict(mode="stream", state="other")}
            contract = dict(cases=cases, views=views)
            file = root / "approved.json"
            file.write_text(json.dumps(dict(events=contract)))
            git(root, "add", "--", graph.name, file.name)
            git(root, "commit", "--quiet", "-m", "Approve independent state groups")
            reference = git(root, "rev-parse", "HEAD").stdout.strip()
            saved = graph.read_bytes()
            baseline = dict(file=file.name)
            changes = dict(baseline=baseline, revise_states={"present": {"saved": [3]}})
            observations = {
                "saved": {"present": dict(trace=[ROW, END], state=[3]), "empty": dict(trace=[END], state=[])},
                "other": {"present": dict(trace=[ROW, END], state=[2]), "empty": dict(trace=[END], state=[])},
            }
            collateral = dict(observations, other=dict(observations["other"], present=dict(trace=[ROW, END], state=[3])))
            trials = (
                ("scope_required", dict(baseline=baseline), observations, "release_probe_event_mismatch"),
                ("outside_scope", changes, collateral, "release_probe_event_mismatch"),
                ("unknown_case", dict(changes, revise_states={"unknown": {"saved": [3]}}),
                 observations, "release_probe_contract_changed"),
                ("no_change", dict(changes, revise_states={"present": {"saved": [1]}}),
                 observations, "release_probe_contract_changed"),
                ("unchecked_old_group", dict(changes, revise_states={"present": {"unused": [3]}}),
                 observations, "release_probe_contract_changed"),
                ("removed_check", dict(changes, baseline=dict(baseline, revise_views=["saved"]),
                                       set_views={"saved": views["other"]}),
                 observations, "release_probe_contract_changed"),
            )
            for name, policy, report, code in trials:
                with self.subTest(name=name):
                    reply, result = self.deliver(root, graph, name, json.dumps(report), policy,
                                                 preserve_from=reference, expected_inputs=inputs)
                    self.assertTrue(reply["isError"], result)
                    self.assertEqual(result["diagnostics"][0]["code"], code)
                    self.assertEqual(graph.read_bytes(), saved)
                    self.assertFalse((root / name).exists())
            reply, result = self.deliver(root, graph, "approved_state", json.dumps(observations), changes,
                                         preserve_from=reference, expected_inputs=inputs, export_contract=True)
            self.assertFalse(reply["isError"], result)
            receipt = result["native_probe"]
            self.assertEqual(receipt["revised_event_states"], {"present": ["saved"]})
            self.assertNotIn("revised_event_views", receipt)
            persisted = receipt["event_contract"]["events"]
            self.assertEqual(persisted, dict(cases=dict(cases, present=dict(
                cases["present"], state=dict(cases["present"]["state"], saved=[3]),
            )), views=views, follow_exports=False))

    def deliver(self, root, graph, output, events, contract, *, metrics=False, preserve_from=None,
                export_contract=False, edits=(), dry_run=False, expected_inputs=None, mutate_inputs=False):
        metric_body = r'''
    FILE *metrics = fopen(argv[2], "wb");
    if (!metrics || fputs("{\"scenarios\":2}", metrics) == EOF || fclose(metrics)) return 11;
''' if metrics else ""
        input_body = ""
        if expected_inputs is not None:
            expected = json.dumps(expected_inputs, sort_keys=True, separators=(",", ":"))
            input_body = f'''
    FILE *inputs = fopen(argv[argc - 1], "rb");
    if (!inputs) return 13;
    char input[{len(expected) + 1}] = {{0}};
    if (fread(input, 1, {len(expected)}, inputs) != {len(expected)} ||
        fgetc(inputs) != EOF || fclose(inputs) || strcmp(input, {json.dumps(expected)})) return 14;
'''
            if mutate_inputs:
                input_body += '''
    inputs = fopen(argv[argc - 1], "wb");
    if (!inputs || fputs("{}", inputs) == EOF || fclose(inputs)) return 15;
'''
        source = f'''
#include <stdio.h>
#include <string.h>
int main(int argc, char **argv) {{
    if (argc != {3 + metrics + (expected_inputs is not None)}) return 10;
{metric_body}
{input_body}
    FILE *report = fopen(argv[argc - {1 if expected_inputs is None else 2}], "wb");
    if (!report || fputs({json.dumps(events)}, report) == EOF || fclose(report)) return 12;
    return 0;
}}
'''
        probe = compile_probe(root, f"{output}-observer", source)
        policy = root / "approved.json"
        settings = dict(format=1, artifact="executable", native_probe=dict(
            probe, events=contract, metrics=metrics, export_event_contract=export_contract,
        ))
        if preserve_from is not None:
            settings["preserve_from"] = preserve_from
        policy.write_text(json.dumps(settings))
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
            revision = json.loads(graph.read_text())["revision"]
            return call(self.binary, graph, "deliver", dict(revision=revision, edits=list(edits), output=output,
                                                            dry_run=dry_run))
