"""Verify parameter propagation is scoped, works through recursion, and edits atomically."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.parameter_flow import calibrated, graph, step


class ParameterFlowTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_selected_roots_and_legacy_callers_keep_their_context_through_recursion(self):
        with TemporaryDirectory() as work:
            result = calibrated(self.binary, Path(work).resolve(), 3)
            self.assertEqual(result["results_before"], 48)
            self.assertEqual(result["results_after"], 48)
            self.assertEqual(result["propagated"]["fallback_calls"], 1)

    def test_unknown_prior_args_and_unselected_public_signatures_refuse_the_whole_batch(self):
        with TemporaryDirectory() as work:
            root = Path(work).resolve()
            for mode, issue in (("conflict", "parameter_previous_value_mismatch"),
                                ("public_gap", "parameter_crosses_public_boundary")):
                with self.subTest(mode=mode):
                    project = root / f"{mode}.spg.json"
                    edit, argument, boundary = graph(self.binary, project, 3, **{mode: True})
                    saved = project.read_bytes()
                    response, _ = step(self.binary, project, "apply", dict(revision=1, edits=[edit]), ok=False)
                    self.assertEqual(response["diagnostics"][0]["code"], issue)
                    self.assertEqual(response["diagnostics"][0]["node"],
                                     argument if mode == "conflict" else boundary)
                    self.assertEqual(project.read_bytes(), saved)


if __name__ == "__main__":
    unittest.main()
