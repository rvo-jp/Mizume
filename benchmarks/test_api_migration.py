import tempfile
import unittest
from pathlib import Path

from api_migration import ARTIFACTS, ROOT, grade, inspect_solution, submit, write_project


class MigrationOracleTests(unittest.TestCase):
    def test_bypassing_fee_passes_results_and_fails_substitution(self):
        binary = ROOT / "target/release/coctra"
        for arm in ARTIFACTS:
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                write_project(arm, root, binary, 2, 0, "exception")
                source = root / ARTIFACTS[arm]
                if arm == "coctra":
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
