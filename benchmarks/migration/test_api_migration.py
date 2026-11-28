import tempfile
import unittest
from pathlib import Path

from benchmarks.migration.api_migration import ARTIFACTS, grade, write_project
from benchmarks.support import ROOT, inspect_solution, submit


class MigrationOracleTests(unittest.TestCase):
    def test_bypassing_fee_passes_results_and_fails_substitution(self):
        binary = ROOT / "target/release/mizume"
        for arm in ARTIFACTS:
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                write_project(arm, root, binary, 2, 0, "exception")
                source = root / ARTIFACTS[arm]
                if arm == "mizume":
                    snapshot, names = inspect_solution(binary, source)
                    route, = names[None, "route_0001"]
                    body = snapshot["nodes"][str(route)]["result"]
                    left, right = snapshot["nodes"][str(body)]["args"]
                    submit(binary, source, [{"op": "begin", "revision": snapshot["revision"]},
                           {"op": "replace", "id": body, "node": {
                               "kind": "binary", "op": "add", "left": left, "right": right}},
                           {"op": "commit"}])
                else:
                    old, new = (("rates::fee(n.wrapping_add(1), -2)", "n.wrapping_sub(1)") if arm == "rust"
                                else ("rates::fee(n + 1, -2)", "n - 1"))
                    text = source.read_text()
                    self.assertEqual(text.count(old), 1)
                    source.write_text(text.replace(old, new))
                before = source.read_bytes()
                results = grade(arm, root, binary, 2, 0, "exception")
                self.assertTrue(all(results["ordinary"]))
                self.assertFalse(all(results["substituted"]))
                self.assertEqual(source.read_bytes(), before)

    def test_hidden_route_is_rejected_at_the_client_boundary(self):
        binary = ROOT / "target/release/mizume"
        for arm in ARTIFACTS:
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                write_project(arm, root, binary, 2, 0, "uniform")
                source = root / ARTIFACTS[arm]
                if arm == "mizume":
                    snapshot, names = inspect_solution(binary, source)
                    route, = names[None, "route_0001"]
                    submit(binary, source, [{"op": "begin", "revision": snapshot["revision"]},
                           {"op": "insert", "node": {"kind": "module", "name": "hidden",
                            "functions": [route], "exports": []}}, {"op": "commit"}])
                else:
                    old, new = (("pub fn route_0001", "fn route_0001") if arm == "rust" else
                                ("std::int32_t route_0001", "static std::int32_t route_0001"))
                    before = source.read_text()
                    self.assertEqual(before.count(old), 1)
                    source.write_text(before.replace(old, new))
                with self.assertRaises(ValueError) as error:
                    grade(arm, root, binary, 2, 0, "uniform")
                if arm == "mizume":
                    self.assertIn("private_callee", error.exception.codes)
                else:
                    self.assertIn("route_0001", str(error.exception))
