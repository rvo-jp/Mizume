import hashlib
import random
import unittest

from benchmarks.agents.compare import ARTIFACTS
from benchmarks.migration.migration_report import public_edit_observation, summarize


def fixture(mode="pilot"):
    repetitions = 1 if mode == "pilot" else 5
    config = {"mode": mode, "model": "gpt-6.2-sol", "repetitions": repetitions, "callers": 200, "unrelated": 200, "seed": 0,
              "seconds_limit": 180, "token_limit": 350_000}
    rng = random.Random(0)
    rows = []
    for r in range(1, repetitions + 1):
        order = list(ARTIFACTS)
        rng.shuffle(order)
        for arm in order:
            for phase in ("uniform", "exception"):
                marker = hashlib.sha256(f"{arm}-{phase}-{r}".encode()).hexdigest()
                rows.append({"arm": arm, "repetition": r, "phase": phase, "input_sha256": "a"*64 if phase=="uniform"
                             else rows[-1]["output_sha256"], "output_sha256": marker, "session_sha256": marker,
                             "input_tokens": 30 if arm=="mizume" else 100, "output_tokens": 13,
                             "within_token_budget": True, "agent_status": 0, "failure": None, "seconds": 0.1, "tool_calls": 1,
                             "mizume_trace": [{"committed_revision": 4}] if arm=="mizume" else [],
                             "observed_only_mizume_tools": arm=="mizume",
                             "checks": {"ordinary": [True]*5, "substituted": [True]*5}, "passed": True})
    return config, rows


class PublicationTests(unittest.TestCase):
    def test_public_edit_counts_reads_and_refusals_around_the_successful_receipt(self):
        failed = {"tool": "apply", "status": "failed", "published_variants": [{"updated_calls": 8}]}
        trace = [{"tool":"overview"}, failed, {"tool":"apply", "committed_revision": 3},
                 {"tool":"apply", "committed_revision":4, "published_variants":[{"updated_calls":200}]},
                 {"tool":"nodes","status":"failed"}, {"tool":"overview"}, {"tool":"verify"}]
        self.assertIsNone(public_edit_observation(trace[:3]))
        self.assertEqual(public_edit_observation(trace),
                         {"revision":4, "updated":[200], "preceding_reads":1, "preceding_refusals":1,
                          "subsequent_reads":2, "subsequent_refusals":1, "selectors":None})

    def test_comparison_rejects_unregistered_model_and_inconsistent_usage(self):
        config, rows = fixture("comparison")
        with self.assertRaisesRegex(ValueError, "registered model"):
            summarize({**config, "model":"other"}, rows)
        for updates in ({"input_tokens": -1}, {"input_tokens": 350000}, {"agent_status": 1}):
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                summarize(config, [{**rows[0], **updates}, *rows[1:]])

    def test_complete_threshold_requires_both_baselines_and_five_completions(self):
        config, rows = fixture("comparison")
        verdict = summarize(config, rows)["assessment"]
        self.assertEqual(verdict["within_input_target_by_baseline"], {"rust": True, "cpp": True})
        rows[-1]["passed"] = False
        rows[-1]["checks"]["substituted"][0] = False
        self.assertEqual(summarize(config, rows)["assessment"]["status"], "insufficient_completed_trials")

    def test_pilot_missing_evidence_and_handoff(self):
        config, rows = fixture()
        self.assertEqual(summarize(config, rows)["assessment"]["status"], "pilot")
        with self.assertRaises(ValueError):
            summarize(config, rows[:-1])
        rows[1]["input_sha256"] = "d"*64
        with self.assertRaises(ValueError):
            summarize(config, rows)

    def test_public_handoff_requires_isolated_regression_and_distinct_source(self):
        config, rows = fixture()
        config["scenario"] = "public"
        groups = ("legacy", "adjustable", "routes", "reserves")
        for row in rows:
            row["checks"] = {f"{variant}.{group}": [True] * 5 for group in groups
                             for variant in ("ordinary", "substitute_new", "substitute_old")}
            if row["phase"] == "uniform":
                row["phase"] = "migration"
            else:
                row.update(phase="recovery", handoff_sha256=row["input_sha256"], input_sha256="f"*64,
                           fault_checks={g: [g != "legacy"]*5 for g in groups})
        self.assertEqual(summarize(config, rows)["stages_recorded"], 6)
        for diff in ({"handoff_sha256":"b"*64}, {"input_sha256":rows[1]["handoff_sha256"]},
                     {"fault_checks":{**rows[1]["fault_checks"], "routes":[False]*5}}):
            with self.subTest(diff=diff), self.assertRaises(ValueError):
                summarize(config, [rows[0], {**rows[1], **diff}, *rows[2:]])
        unavailable = {**rows[1], "input_tokens":0, "output_tokens":0, "tool_calls":0, "seconds":0,
                       "checks":None, "passed":False, "session_sha256":None, "agent_status":None,
                       "failure":"injection_unavailable"}
        unavailable.pop("fault_checks")
        unavailable.pop("output_sha256")
        result = summarize(config, [rows[0], unavailable, *rows[2:]])
        arm = result["summary"][unavailable["arm"]]
        self.assertEqual(arm["completed"], 0)
        self.assertEqual(arm["phase_costs"]["recovery"], {
            "stages_recorded": 1, "accepted": 0, "setup_failures": 1, "observed_input_tokens_all_attempts": 0,
            "missing_input_usage": 0, "median_accepted": None})
        migration = arm["phase_costs"]["migration"]
        self.assertEqual(migration["median_accepted"]["input_tokens"], rows[0]["input_tokens"])
        self.assertIsNone(migration["median_accepted"]["cached_input_tokens"])
        timeout = {**rows[1], "agent_status": None, "failure": "timeout", "passed": False, "checks": None,
                   "input_tokens": None, "output_tokens": None, "within_token_budget": None}
        recovery = summarize(config, [rows[0], timeout, *rows[2:]])["summary"][timeout["arm"]]["phase_costs"]["recovery"]
        self.assertEqual((recovery["missing_input_usage"], recovery["setup_failures"]), (1, 0))


class HandshakeMaintenanceTests(unittest.TestCase):
    def test_shared_controls_and_two_distinct_kernel_conditions(self):
        from benchmarks.agents.handshake_calibration import BINARIES
        from benchmarks.recovery.recovery_examples import starting_examples
        from benchmarks.migration.public_migration import wrap
        from copy import deepcopy
        config, _ = fixture("comparison")
        config.update(scenario="public", handshake_binaries=BINARIES, environment={"mizume_sha256": BINARIES["after"]})
        cases = starting_examples(200, 200)
        expected = [case[-1] for case in cases]
        fault = [wrap(args[0] - 3) if name == "fee" else wanted for _, name, args, wanted in cases]
        checks = {f"{variant}.{group}": [True]*5 for variant in ("ordinary","substitute_old","substitute_new")
                  for group in ("legacy","adjustable","routes","reserves")}
        rows = []
        rng = random.Random(0)
        for rep in range(1, 6):
            conditions = ["before", "after", "rust", "cpp"]
            rng.shuffle(conditions)
            for condition in conditions:
                arm = "mizume" if condition in BINARIES else condition
                for phase in ("migration", "recovery"):
                    key = hashlib.sha256(f"{condition}/{rep}/{phase}".encode()).hexdigest()
                    row = dict(arm=arm, phase=phase, repetition=rep, condition=condition, input_sha256="a"*64,
                               output_sha256=key, session_sha256=key, input_tokens=100, output_tokens=4, seconds=1,
                               tool_calls=1, agent_status=0, failure=None, within_token_budget=True, passed=True,
                               checks=checks, examples_preserved=True, example_results=expected, starting_examples=expected,
                               binary_sha256=BINARIES["before" if condition == "before" else "after"])
                    if arm == "mizume":
                        row.update(observed_only_mizume_tools=True, starting_revision=3, mizume_trace=[{
                            "tool":"apply","diagnostics":[],"requested_revision":3,"committed_revision":4}])
                    if phase == "recovery":
                        row.update(handoff_sha256=rows[-1]["output_sha256"], starting_examples=fault,
                                   fault_checks={g:[g != "legacy"]*5 for g in ("legacy","adjustable","routes","reserves")})
                    rows.append(row)
        result = summarize(config, rows)
        self.assertEqual([s["completed"] for s in result["summary"].values()], [5]*4)
        self.assertTrue(all(x["observation"]["used_starting_revision"] for x in result["summary"]["after"]["first_edits"]))
        for changes in ({"starting_examples": fault}, {"examples_preserved": False}, {"binary_sha256": "b"*64},
                        {"condition":"unregistered"}, {"session_sha256":rows[1]["session_sha256"]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                summarize(config, [{**rows[0], **changes}, *rows[1:]])
        # A timed-out session with a correct source still fails. Keep every other condition and exclude its recovery.
        failed = deepcopy(rows[0])
        failed.update(passed=False, failure="timeout", agent_status=None)
        outcome = summarize(config, [failed, *rows[2:]])
        self.assertIsNone(outcome["summary"][failed["condition"]]["median_complete"])
