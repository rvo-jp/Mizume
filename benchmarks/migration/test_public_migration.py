import json
import shutil
import tempfile
import unittest
from pathlib import Path

from benchmarks.migration.migration_replay import check_receipts
from benchmarks.migration.public_migration import (ARTIFACTS, GraphEdits, InjectionUnavailable, all_pass, check, function,
                              inject_in_copy, inspect_solution, make_public, replace, run, verify_fault)
from benchmarks.support import regression_binary


class PublicContractTests(unittest.TestCase):
    binary = regression_binary()

    def test_one_kernel_edit_preserves_the_public_contract_at_scale(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bindings = make_public("mizume", root, self.binary, 200, 200, False)
            source = root / ARTIFACTS["mizume"]
            graph, _ = inspect_solution(self.binary, source)
            edit = {"op":"introduce_variant", "function":{"module":"rates", "name":"fee"},
                    "literal":{"value":3}, "name":"delta", "variant":"fee_with_delta", "caller_modules":["routes"]}
            requests = [
                {"jsonrpc":"2.0", "id":1, "method":"initialize", "params":{"protocolVersion":"2025-06-18",
                 "capabilities":{}, "clientInfo":{"name":"public-contract-check","version":"1"}}},
                {"jsonrpc":"2.0", "method":"notifications/initialized"},
                {"jsonrpc":"2.0", "id":2, "method":"tools/call", "params":{"name":"apply",
                 "arguments":{"revision":graph["revision"], "edits":[edit]}}},
            ]
            code, out, err, _ = run([self.binary, "mcp", source], root, 30,
                                     "".join(json.dumps(request) + "\n" for request in requests))
            self.assertEqual(code, 0, err)
            response = json.loads(out.splitlines()[-1])["result"]
            self.assertFalse(response["isError"], response)
            receipt = json.loads(response["content"][0]["text"])
            self.assertEqual(receipt["revision"], graph["revision"] + 1)
            self.assertEqual(receipt["refactorings"][0]["updated_calls"], 200)
            self.assertEqual(receipt["verified_migration"], {
                "base_revision":graph["revision"], "legacy":bindings["rates", "fee"],
                "variant":receipt["refactorings"][0]["variant"], "default":3,
                "migrated_calls":200, "preserved_calls":0, "checked_base_nodes":len(graph["nodes"])})
            self.assertTrue(all_pass(check("mizume", root, self.binary, 200, 200, True, bindings)))
            inject_in_copy("mizume", root, self.binary)
            self.assertEqual(verify_fault("mizume", root, self.binary, 200, 200, bindings)["legacy"], [False]*5)

    def test_protected_wrapper_keeps_its_contract_during_external_substitution(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            bindings = make_public("mizume", project, self.binary, 200, 200, False)
            source = project / ARTIFACTS["mizume"]
            starter, _ = inspect_solution(self.binary, source)
            edit = {"op": "introduce_variant", "function": {"module": "rates", "name": "fee"},
                    "literal": {"value": 3}, "name": "delta", "variant": "fee_with_delta",
                    "caller_modules": ["routes"], "retain_delegation": "Existing external clients keep the default fee."}
            code, output, err, _ = run([self.binary, "call", source, "apply",
                                        json.dumps({"revision": starter["revision"], "edits": [edit]})], project, 10)
            self.assertEqual(code, 0, err)
            receipt = json.loads(output)["verified_migration"]
            self.assertEqual(receipt["migrated_calls"], 200)
            graph, _ = inspect_solution(self.binary, source)
            guard = graph["nodes"][str(receipt["retained_requirement"])]
            self.assertEqual(guard["delegation"], {"function": receipt["variant"], "default": 3})
            check_receipts([{"committed_revision": graph["revision"], "verified_migration": receipt}], starter, graph)
            wrong = {**receipt, "retained_requirement": receipt["variant"]}
            with self.assertRaisesRegex(ValueError, "retained forwarding"):
                check_receipts([{"committed_revision": graph["revision"], "verified_migration": wrong}], starter, graph)
            submitted = source.read_bytes()
            self.assertTrue(all_pass(check("mizume", project, self.binary, 200, 200, True, bindings)))
            self.assertEqual(source.read_bytes(), submitted)

            # A route through the protected wrapper is behaviorally correct in the ordinary client.
            # Substitution must still expose the unintended dependency.
            nodes = graph["nodes"]
            caller = bindings["routes", "route_0199"]
            site = nodes[str(caller)]["result"]
            first, second = nodes[str(site)]["args"]
            changes = GraphEdits(graph["revision"], graph["next_id"])
            replace(changes, site, {"kind": "call", "function": receipt["legacy"], "args": [first]})
            changes.requests.append({"op": "remove", "id": second})
            changes.commit(self.binary, source)
            outcomes = check("mizume", project, self.binary, 200, 200, True, bindings)
            self.assertTrue(all(all(v) for v in outcomes["ordinary"].values()))
            self.assertEqual(outcomes["substitute_old"]["routes"], [False] * 5)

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
                if arm == "mizume":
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
                    if arm == "mizume":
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
                    if arm != "mizume":
                        compile_provider = (["cargo", "build", "--offline", "--target-dir", "target", "--lib"] if arm == "rust" else
                                            ["clang++", "-std=c++20", "-fsyntax-only", "legacy.cpp", "adjustable.cpp", "solution.cpp"])
                        code, _, stderr, _ = run(compile_provider, root, 30)
                        self.assertEqual(code, 0, stderr)
                    with self.assertRaises(ValueError) as failure:
                        check(arm, root, self.binary, 2, 0, True, bindings, ordinary_only=True)
                    if arm == "mizume":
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

    def test_approved_exception_distinguishes_overpropagation_and_hidden_dependency(self):
        from benchmarks.migration.public_exception import change_route, check_stage

        variants = ("ordinary","substitute_new","substitute_old")
        for arm in ARTIFACTS:
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                make_public(arm, root, self.binary, 2, 0, True)
                check_stage(arm, root, self.binary, 2, 0, {(variant,"exception") for variant in variants})
                change_route(arm, root, self.binary, 1)
                check_stage(arm, root, self.binary, 2, 0, set())
                source = root / ARTIFACTS[arm]
                normal = source.read_bytes()
                change_route(arm, root, self.binary, 0)
                check_stage(arm, root, self.binary, 2, 0, {(variant,"routes") for variant in variants})
                source.write_bytes(normal)
                # Incorrectly route the exception through the legacy API, compensating
                # for its default so ordinary inputs still return the right values.
                if arm == "mizume":
                    graph, names = inspect_solution(self.binary, source)
                    route = function(names,"routes","route_0001")
                    site = graph["nodes"][str(route)]["result"]
                    arg, delta = graph["nodes"][str(site)]["args"]
                    edits = GraphEdits(graph["revision"],graph["next_id"])
                    via_old = edits.node("call",function=function(names,"rates","fee"),args=[arg])
                    replace(edits, delta, {"kind":"i32","value":5})
                    replace(edits, site, {"kind":"binary","op":"subtract","left":via_old,"right":delta})
                    edits.commit(self.binary,source)
                else:
                    old, new = (("rates::fee_with_delta(n.wrapping_add(1), -2)", "rates::fee(n.wrapping_add(1)).wrapping_sub(5)")
                                if arm=="rust" else ("rates::fee_with_delta(n + 1, -2)", "(rates::fee(n + 1) - 5)"))
                    text = source.read_text()
                    self.assertEqual(text.count(old),1)
                    source.write_text(text.replace(old,new))
                check_stage(arm,root,self.binary,2,0,{("substitute_old","exception")})
