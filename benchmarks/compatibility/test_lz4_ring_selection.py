"""Check the approved-library boundary and atomic retention of distinguishing observations."""

import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import which
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.compatibility.lz4_public_abi import request
from benchmarks.compatibility.lz4_ring_selection import MAXIMUM, OFFSET, SYMBOL, prepare, scalar
from benchmarks.migration.api_migration import ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class NativeOracleSelectionTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_approved_oracle_observations_are_retained_only_with_the_candidate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            header = root / "published.h"
            header.write_text(f"extern int {SYMBOL}(int maximum_block_size);\n")
            marker = root / "library-was-loaded"
            correct = (f"if (n < 0 || n > {MAXIMUM}) return 0; "
                       f"return (n < 16 ? 16 : n) + {OFFSET};")
            other = f"""
#include <stdio.h>
__attribute__((constructor)) static void mark_load(void) {{
    FILE *marker = fopen({json.dumps(str(marker))}, "wb");
    if (marker) fclose(marker);
}}
int {SYMBOL}(int n) {{
    if (n < 0 || n == {MAXIMUM}) return -42;
    {correct}
}}
"""
            sources = {
                "reference": f"int {SYMBOL}(int n) {{ {correct} }}",
                "other": other,
            }

            def compile_image(name):
                source = root / f"{name}.c"
                source.write_text(sources[name])
                image = root / library_name(name)
                run(["clang", "-std=c17", *SHARED_COMPILER_OPTIONS, source, "-o", image],
                    cwd=root, check=True, timeout=10, capture_output=True)
                return image

            approved = compile_image("reference")
            different = compile_image("other")
            old = scalar(ctypes.CDLL(str(approved)))
            graph = root / "selected.spg.json"
            operation, candidates, entry = prepare(self.binary, graph, old)
            original = graph.read_bytes()
            digest = sha256(approved.read_bytes()).hexdigest()
            oracle = dict(file=approved.name, header=header.name, sha256=digest, export=entry)
            artifact = library_name("selected")

            def publish(authority, success=True):
                return request(self.binary, graph, "deliver", dict(
                    revision=1, edits=[dict(operation, native_oracle=authority)],
                    artifact="dylib", output=artifact), success=success)[0]

            wrong_archive = dict(oracle, file=different.name)
            refused = publish(wrong_archive, success=False)
            self.assertEqual(refused["diagnostics"][0]["code"], "external_library_approval_mismatch")
            self.assertFalse(marker.exists())
            self.assertEqual(graph.read_bytes(), original)
            self.assertFalse((root / artifact).exists())

            wrong_archive["sha256"] = sha256(different.read_bytes()).hexdigest()
            refused = publish(wrong_archive, success=False)
            issue = refused["diagnostics"][0]
            self.assertEqual(issue["code"], "native_oracle_disagreement")
            self.assertEqual(issue["call_synthesis"]["oracle_result"], -42)
            self.assertTrue(marker.exists())
            self.assertEqual(graph.read_bytes(), original)
            self.assertFalse((root / artifact).exists())

            result = publish(oracle)
            self.assertEqual(result["completed_call"]["callee"], candidates[0])
            observations = result["completed_call"]["native_oracle"]["observations"]
            self.assertEqual([case["remaining"] for case in observations], [2, 1])
            saved = graph.read_bytes()
            state = json.loads(saved)
            for case in observations:
                requirement = state["nodes"][str(case["requirement"])]
                self.assertEqual(requirement["targets"], [entry])
                self.assertIn(digest, requirement["statement"])
                self.assertTrue(requirement["retained"])
                self.assertEqual(requirement["expected_result"], old(*requirement["inputs"]))
                self.assertIn(case["requirement"], result["verified_requirements"])
            compiled = scalar(ctypes.CDLL(str(root / artifact)))
            inputs = [-2**31, -1, 0, 1, 16, MAXIMUM, MAXIMUM + 1, 2**31 - 1]
            self.assertEqual([compiled(value) for value in inputs], [old(value) for value in inputs])

            function = state["nodes"][str(operation["function"])]
            call_node = state["nodes"][str(function["result"])]
            regression = dict(op="replace", id=function["result"], node=dict(call_node, function=candidates[2]))
            denied, _ = request(self.binary, graph, "apply", dict(
                revision=state["revision"], verify=True, edits=[regression]), success=False)
            self.assertEqual(denied["diagnostics"][0]["code"], "function_example_failed")
            self.assertEqual(graph.read_bytes(), saved)
