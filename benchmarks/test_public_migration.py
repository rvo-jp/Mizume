import shutil
import tempfile
import unittest
from pathlib import Path

from public_migration import (ARTIFACTS, ROOT, GraphEdits, InjectionUnavailable, all_pass, check, function,
                              inject_in_copy, inspect_solution, make_public, replace, run, verify_fault)


class PublicContractTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def test_old_client_only_breaks_and_an_indirect_route_is_detected(self):
        for arm in ARTIFACTS:
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "accepted"
                root.mkdir()
                bindings = make_public(arm, root, self.binary, 2, 2, True)
                self.assertTrue(all_pass(check(arm, root, self.binary, 2, 2, True, bindings)))
                handoff = Path(temp) / "handoff"
                shutil.copytree(root, handoff)
                inject_in_copy(arm, handoff, self.binary)
                observations = verify_fault(arm, handoff, self.binary, 2, 2, bindings)
                self.assertEqual(observations["legacy"], [False] * 5)
                for group in ("adjustable", "routes", "reserves"):
                    self.assertEqual(observations[group], [True] * 5)

                source = root / ARTIFACTS[arm]
                if arm == "coctra":
                    snapshot, names = inspect_solution(self.binary, source)
                    nodes = snapshot["nodes"]
                    route = function(names, "routes", "route_0001")
                    call = nodes[str(route)]["result"]
                    first, second = nodes[str(call)]["args"]
                    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
                    replace(edits, call, {"kind": "call", "function": bindings["rates", "fee"], "args": [first]})
                    edits.requests.append({"op":"remove", "id":second})
                    edits.commit(self.binary, source)
                else:
                    n = "n.wrapping_add(1)" if arm == "rust" else "n + 1"
                    before = source.read_text()
                    self.assertEqual(before.count(f"rates::fee_with_delta({n}, 3)"), 1)
                    source.write_text(before.replace(f"rates::fee_with_delta({n}, 3)", f"rates::fee({n})"))
                results = check(arm, root, self.binary, 2, 2, True, bindings)
                self.assertTrue(all(all(items) for items in results["ordinary"].values()))
                self.assertTrue(all(all(items) for items in results["substitute_new"].values()))
                self.assertEqual(results["substitute_old"]["routes"], [False] * 5)

    def test_hidden_and_wrong_type_in_public_legacy_interface(self):
        for arm in ARTIFACTS:
            for fault in ("visibility", "type"):
                with self.subTest(arm=arm, fault=fault), tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    bindings = make_public(arm, root, self.binary, 2, 0, True)
                    if arm == "coctra":
                        source = root / ARTIFACTS[arm]
                        old = bindings["rates", "fee"]
                        graph, _ = inspect_solution(self.binary, source)
                        nodes = graph["nodes"]
                        edits = GraphEdits(graph["revision"], graph["next_id"])
                        if fault == "visibility":
                            (module, rates), = [(int(i), n) for i, n in nodes.items()
                                                if n["kind"] == "module" and n["name"] == "rates"]
                            replace(edits, module, {**rates, "exports": [i for i in rates["exports"] if i != old]})
                        else:
                            legacy = nodes[str(old)]
                            boolean = edits.binary("equal", legacy["result"], edits.integer(0))
                            replace(edits, old, {**legacy, "result": boolean, "returns": "bool"})
                        edits.commit(self.binary, source)
                    elif arm == "rust":
                        legacy = root / "legacy.rs"
                        legacy.write_text("fn fee(n:i32)->i32 { fee_with_delta(n,3) }" if fault == "visibility"
                                          else "pub fn fee(n:i32)->i64 { i64::from(fee_with_delta(n,3)) }")
                    else:
                        header = root / "rates.hpp"
                        declaration = "std::int32_t fee(std::int32_t);"
                        header.write_text(header.read_text().replace(declaration, "" if fault == "visibility"
                                                                      else "std::int64_t fee(std::int32_t);"))
                        legacy = root / "legacy.cpp"
                        body = "return fee_with_delta(n,3);"
                        result = "std::int32_t" if fault == "visibility" else "std::int64_t"
                        legacy.write_text(f'#include "rates.hpp"\nnamespace rates {{ {result} fee(std::int32_t n) {{ {body} }} }}')
                    if arm != "coctra":
                        compile_provider = (["cargo", "build", "--offline", "--lib"] if arm == "rust" else
                                            ["clang++", "-std=c++20", "-fsyntax-only", "legacy.cpp", "adjustable.cpp", "solution.cpp"])
                        code, _, stderr, _ = run(compile_provider, root, 30)
                        self.assertEqual(code, 0, stderr)
                    with self.assertRaises(ValueError) as failure:
                        check(arm, root, self.binary, 2, 0, True, bindings, ordinary_only=True)
                    if arm == "coctra":
                        self.assertIn("private_callee" if fault == "visibility" else "type_mismatch", failure.exception.codes)
                    else:
                        self.assertIn("fee", str(failure.exception))

    def test_ambiguous_injection_leaves_source_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            make_public("rust", root, self.binary, 2, 0, True)
            legacy = root / "legacy.rs"
            original = b"pub fn fee(n:i32)->i32 { let delta=3; fee_with_delta(n,delta) }\n"
            legacy.write_bytes(original)
            with self.assertRaises(InjectionUnavailable):
                inject_in_copy("rust", root, self.binary)
            self.assertEqual(legacy.read_bytes(), original)
            original = b"/// The fee is 3.\r\n/// Keep this 3.\r\npub fn fee(n:i32)->i32 { fee_with_delta(n,3) }\r\n"
            legacy.write_bytes(original)
            inject_in_copy("rust", root, self.binary)
            self.assertEqual(legacy.read_bytes(), original.replace(b"(n,3)", b"(n,-3)"))
