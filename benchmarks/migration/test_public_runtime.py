import unittest

from benchmarks.migration.public_runtime import ARTIFACTS, ROUNDS, SEED, assess, expected, rounds_for, schedule, targets


class NativeReportTests(unittest.TestCase):
    def test_scaled_workload_preserves_every_route_and_the_call_budget(self):
        for callers in (2, 32, 200):
            calls = list(targets(callers))
            self.assertEqual(len(calls), callers + 2)
            self.assertEqual(calls[-1], ("routes", f"route_{callers - 1:04d}"))
            self.assertLess(26_476_544 - len(calls) * rounds_for(callers), len(calls))
            self.assertLessEqual(len(calls) * rounds_for(callers), 26_476_544)
        # Hand-compute two routes at seed 0: increments 3, -7, 3, 4.
        self.assertEqual(expected(0, 1, 2), 334975)
        with self.assertRaises(ValueError):
            rounds_for(0)

    def test_runtime_decision_requires_every_receipt_and_seven_timed_successes(self):
        accepted = {(arm, i): f"{arm}-{i}" for arm in ARTIFACTS for i in range(1, 6)}
        header = dict(rounds=ROUNDS, seed=SEED, shuffle_seed=0, warmups=1, timed_runs=7)
        rows = [dict(arm=arm, repetition=i, source_sha256=d, executable_sha256="c"*64, checks=[0, 0, 1]) for (arm, i), d in sorted(accepted.items())]
        for lap, (arm, i) in schedule(accepted):
            wall = 500 if lap == 0 else (120 if arm == "mizume" else 100)
            rows.append(dict(arm=arm, repetition=i, lap=lap, exit=0, wall_ns=wall, user_seconds=0.01,
                             system_seconds=0.001, max_rss_bytes=2048))
        verdict = assess(header, rows, accepted)
        self.assertEqual(verdict["summary"]["mizume"]["medians"]["wall_ns"], 120)
        self.assertEqual(verdict["within_native_margin"]["rust"], {"wall_ns": False, "max_rss_bytes": True})
        with self.assertRaisesRegex(ValueError, "out-of-order"):
            assess(header, rows[:-1], accepted)
        rows[-1]["wall_ns"] = 0
        with self.assertRaisesRegex(ValueError, "invalid native"):
            assess(header, rows, accepted)
        rows[-1]["exit"] = 1
        self.assertIsNone(assess(header, rows, accepted)["within_native_margin"])
        rows[0]["source_sha256"] = "different"
        with self.assertRaisesRegex(ValueError, "sources"):
            assess(header, rows, accepted)
