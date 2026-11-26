"""Keep an approved probe's measurements independent of process logs."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.test_release_probe import compile_probe, initialized_executable
from benchmarks.recovery.literal_repair_replay import call


class ReleaseProbeMetricsTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_reports_limits_and_rejects_an_invalid_success_record(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = initialized_executable(self.binary, root)
            original = graph.read_bytes()
            cases = (
                ("pass", '{"runtime_ratio":1.25,"maximum_ratio":3}', 0, None),
                ("reject", '{"runtime_ratio":12.25,"maximum_ratio":3}', 23, "release_probe_failed"),
                ("malformed", '{"maximum_ratio":3,"maximum_ratio":30}', 0, "invalid_release_probe_metrics"),
                ("oversized", ' ' * 4096 + '{"maximum_ratio":3}', 0, "invalid_release_probe_metrics"),
            )
            for name, contents, exit_code, expected in cases:
                with self.subTest(name=name):
                    probe = compile_probe(root, name, f"""
#include <stdio.h>
int main(int argc, char **argv) {{
    if (argc != 3) return 10;
    puts("native probe log on standard output");
    FILE *file = fopen(argv[2], "wb");
    if (!file) return 11;
    if (fputs({json.dumps(contents)}, file) == EOF || fclose(file)) return 12;
    return {exit_code};
}}
""")
                    policy = root / "approved.json"
                    policy.write_text(json.dumps(dict(format=1, artifact="executable",
                                                      native_probe=dict(probe, metrics=True))))
                    product = root / f"product-{name}"
                    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                        response, report = call(self.binary, graph, "deliver", dict(
                            revision=1, edits=[], output=product.name))
                    self.assertEqual(graph.read_bytes(), original)
                    self.assertEqual(response["isError"], expected is not None, report)
                    if expected is None:
                        self.assertEqual(report["native_probe"]["metrics"], json.loads(contents))
                        self.assertEqual(report["native_probe"]["artifact_sha256"],
                                         sha256(product.read_bytes()).hexdigest())
                    else:
                        self.assertFalse(product.exists())
                        [diagnostic] = report["diagnostics"]
                        self.assertEqual(diagnostic["code"], expected)
                        if exit_code:
                            self.assertEqual(diagnostic["release_probe_metrics"], json.loads(contents))
