import hashlib
import random
import unittest

from compare import ARTIFACTS
from migration_report import public_edit_observation, summarize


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
                             "input_tokens": 30 if arm=="coctra" else 100, "output_tokens": 13,
                             "within_token_budget": True, "agent_status": 0, "failure": None, "seconds": 0.1, "tool_calls": 1,
                             "coctra_trace": [{"committed_revision": 4}] if arm=="coctra" else [],
                             "observed_only_coctra_tools": arm=="coctra",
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
