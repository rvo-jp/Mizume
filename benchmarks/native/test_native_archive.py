"""Exercise pinned static C archives through native verification and review."""

import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from platform import machine
from struct import pack
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zlib import crc32

from benchmarks.support import GraphEdits, ROOT, git, regression_binary, run
from benchmarks.migration.retained_preflight import confirmation, project as release_session
from benchmarks.native.portable_artifacts import artifact_architecture
from benchmarks.native.native_format import (
    DYNAMIC_RPATH, LINUX, MMAP_OPTIONS, exported_symbols, installed_names, library_name, loader_name,
)
from benchmarks.support import call, exchange


class NativeArchiveTests(unittest.TestCase):
    binary = regression_binary()

    def test_darwin_archive_build_normalizes_only_unused_index_padding(self):
        def member_header(name, size):
            return f"{name:<16}{0:<12}{0:<6}{0:<6}{'644':<8}{size:<10}`\n".encode()

        name = b"__.SYMDEF SORTED\0\0\0\0"
        archive_start = b"!<arch>\n" + member_header("#1/20", 44) + name
        index_prelude = pack("<I", 8)
        object_offset = 112
        strings = b"_name\0"
        object_member = member_header("adapter.o", 2) + b"\x01\x02"
        script = ROOT / "apps/release-diff/native/normalize_darwin_archive.py"

        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "generated.a"
            for offset in (0, 1):
                with self.subTest(offset=offset):
                    index = index_prelude + pack("<III", offset, object_offset, 8) + strings
                    original = archive_start + index + b"\xff\x7f" + object_member
                    archive.write_bytes(original)
                    code, _, error, _ = run([sys.executable, script, archive], root, 5)
                    if offset == 0:
                        self.assertEqual(code, 0, error)
                        self.assertEqual(archive.read_bytes(), archive_start + index + b"\0\0" + object_member)
                    else:
                        self.assertNotEqual(code, 0)
                        self.assertEqual(archive.read_bytes(), original)

    def test_checked_crc_lowering_uses_the_borrowed_view_and_approved_archive(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ):
            root = Path(directory).resolve()
            os.environ["MIZUME_NATIVE_ARCHIVES"] = str(root)
            approval = "MIZUME_APPROVED_CRC32_ARCHIVE"
            os.environ.pop(approval, None)
            provider = self.make_archive(root, root, "crc-provider", """
                #include <stddef.h>
                unsigned long crc32_z(unsigned long seed, const unsigned char *bytes, size_t len) {
                    unsigned int state = ~(unsigned int)seed;
                    for (; len; --len) {
                        state ^= *bytes++;
                        for (int j = 0; j < 8; ++j)
                            state = (state >> 1) ^ (state & 1 ? 0xedb88320U : 0);
                    }
                    return ~state;
                }
            """)
            wrong = self.make_archive(root, root, "wrong", """
                #include <stddef.h>
                unsigned long crc32_z(unsigned long seed, const unsigned char *bytes, size_t len) {
                    return seed;
                }
                int other(void) { return 0; }
            """)
            graph = root / "program.spg.json"
            folds = self.crc_project(graph)
            reply, pure = call(self.binary, graph, "deliver", dict(revision=1, edits=[], output="pure"))
            self.assertFalse(reply["isError"], pure)
            self.assertNotIn("crc32", pure)
            architecture = artifact_architecture(self.binary)
            implementation = {
                "aarch64": "aarch64_dispatch", "arm64": "aarch64_ieee", "x86_64": "slicing_by_8",
            }[architecture]
            self.assertEqual(pure["crc32_builtin"], dict(implementation=implementation, folds=folds))
            os.environ[approval] = provider
            reply, selected = call(self.binary, graph, "deliver", dict(
                revision=pure["revision"], edits=[], output="selected"))
            self.assertFalse(reply["isError"], selected)
            self.assertEqual(selected["crc32"], dict(archive_sha256=provider, folds=folds))
            self.assertNotIn("crc32_builtin", selected)
            self.assertEqual(selected["artifact"]["sha256"], sha256((root / "selected").read_bytes()).hexdigest())
            self.assertNotEqual(selected["artifact"]["sha256"], pure["artifact"]["sha256"])
            _, events, reports = exchange(self.binary, graph, [("verify", dict(reuse=True))] * 2)
            self.assertTrue(all(not event["result"]["isError"] for event in events), reports)
            self.assertEqual([r["reused_executable_checks"] for r in reports], [0, 0])

            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Keep the checked checksum")
            baseline = git(root, "rev-parse", "HEAD").stdout.strip()
            nodes = json.loads(graph.read_bytes())["nodes"]
            diagnostic_value = next(int(id) for id, node in nodes.items()
                                    if node["kind"] == "i32" and node["value"] == 65)
            reply, committed = call(self.binary, graph, "apply", dict(revision=selected["revision"], edits=[
                dict(op="replace", id=diagnostic_value, node=dict(kind="i32", value=66))]))
            self.assertFalse(reply["isError"], committed)
            revision = committed["revision"]
            request = dict(base_commit=baseline, section="prior_summary", example_scope="affected",
                           compare_baseline=True, reuse=True)
            _, events, reports = exchange(self.binary, graph, [("review", request)] * 2)
            self.assertTrue(all(not event["result"]["isError"] for event in events), reports)
            self.assertEqual(reports[1]["baseline_comparison"]["passes_in_both"], 1)
            self.assertEqual(reports[1]["reused_native_examples"], {"baseline": 0, "candidate": 0})

            policy = root / "release.json"
            policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=baseline)))
            with release_session(self.binary, graph, policy) as session:
                session(dict(revision=revision, edits=[], output="retained-crc",
                             dry_run=True, retain_preflight=True), code="preflight_retention_unavailable")

            old_graph = graph.read_bytes()
            old_binary = (root / "selected").read_bytes()
            incorrect_pin = "a" * 64
            (root / f"{incorrect_pin}.a").write_bytes((root / f"{provider}.a").read_bytes())
            for pin, diagnostic in (
                ("invalid", "invalid_crc32_archive"),
                ("b" * 64, "native_archive_unavailable"),
                (incorrect_pin, "native_archive_digest_mismatch"),
                (wrong, "acceptance_failed"),
            ):
                os.environ[approval] = pin
                reply, refusal = call(self.binary, graph, "deliver", dict(
                    revision=revision, edits=[], output="refused"))
                self.assertTrue(reply["isError"], refusal)
                self.assertIn(diagnostic, [issue["code"] for issue in refusal["diagnostics"]])
                self.assertEqual(graph.read_bytes(), old_graph)
                self.assertEqual((root / "selected").read_bytes(), old_binary)
                self.assertFalse((root / "refused").exists())

            changed = root / "changed.spg.json"
            self.crc_project(changed, mutated_index=255)
            os.environ[approval] = "b" * 64
            reply, pure = call(self.binary, changed, "deliver", dict(revision=1, edits=[], output="changed"))
            self.assertFalse(reply["isError"], pure)
            self.assertNotIn("crc32", pure)
            self.assertNotIn("crc32_builtin", pure)

            collision = root / "collision.spg.json"
            os.environ[approval] = provider
            self.crc_project(collision, other_archive=wrong)
            reply, refused = call(self.binary, collision, "build", dict(output="ambiguous"))
            self.assertTrue(reply["isError"], refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "ambiguous_native_symbol")
            self.assertFalse((root / "ambiguous").exists())

            if implementation == "aarch64_dispatch":
                os.environ.pop(approval)
                extra = self.make_archive(root, root, "simulate_cpu_detection_symbol", """
                    unsigned long getauxval(unsigned long type) { return type; }
                    int other(void) { return 0; }
                """)
                intercepted = root / "cpu-symbol.spg.json"
                self.crc_project(intercepted, other_archive=extra)
                reply, refused = call(self.binary, intercepted, "build", dict(output="cpu-symbol"))
                self.assertTrue(reply["isError"], refused)
                self.assertEqual(refused["diagnostics"][0]["code"], "native_runtime_symbol_conflict")
                self.assertFalse((root / "cpu-symbol").exists())

    def test_retained_library_preflight_cannot_cache_an_optimized_executable_comparison(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "mixed.spg.json"
            self.crc_project(graph, mutated_index=17)
            snapshot = json.loads(graph.read_bytes())
            nodes = snapshot["nodes"]
            step = next(int(id) for id, node in nodes.items()
                        if node["kind"] == "function" and node["name"] == "step")
            exports = GraphEdits(revision=snapshot["revision"], next_id=snapshot["next_id"])
            exports.node("module", name="checksum", functions=[step], exports=[step])
            api = exports.node("c_export", symbol="step_crc", function=step,
                               signature=dict(params=["i32", "i32"], returns="i32"))
            exports.node("requirement", targets=[api], statement="Retain the zero CRC update",
                         retained=True, inputs=[0, 0], expected_result=0)
            exports.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Preserve the executable and library examples")
            baseline = git(root, "rev-parse", "HEAD").stdout.strip()
            table_id = next(int(id) for id, node in nodes.items() if node["kind"] == "i32_table")
            values = nodes[str(table_id)]["values"]
            values[17] ^= 1
            updated = dict(op="replace", id=table_id, node=nodes[str(table_id)])
            current_revision = json.loads(graph.read_bytes())["revision"]
            policy = root / "release.json"
            policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=baseline)))
            request = dict(revision=current_revision, edits=[updated],
                           output=library_name("mixed"), dry_run=True, retain_preflight=True)
            before = graph.read_bytes()
            with release_session(self.binary, graph, policy, MIZUME_APPROVED_CRC32_ARCHIVE="a"*64) as session:
                session(request, code="preflight_retention_unavailable")
            self.assertEqual(graph.read_bytes(), before)
            self.assertFalse((root / request["output"]).exists())

    def crc_project(self, graph, *, mutated_index=None, other_archive=None):
        def signed(n):
            return n if n < (1 << 31) else n - (1 << 32)

        mask = 0xffffffff
        table = [signed(crc32(b"\0", i ^ mask) ^ mask) for i in range(256)]
        if mutated_index is not None:
            table[mutated_index] ^= 1
        g = GraphEdits()
        seed, octet = g.parameters(["seed", "octet"])
        x = lambda: g.binary("bit_xor", g.read(seed), g.read(octet))
        high = g.binary("logical_shift_right", x(), g.integer(8))
        low = g.binary("subtract", x(), g.binary("multiply", high, g.integer(256)))
        lookup = g.node("i32_table", index=low, values=table, default=0)
        shifted = g.binary("logical_shift_right", g.read(seed), g.integer(8))
        step = g.function("step", [seed, octet], g.binary("bit_xor", shifted, lookup))
        folds = []
        matches = []
        for data, expected in (([], -1), ([0], signed((crc32(b"\0") ^ mask) ^ int(mutated_index == 255)))):
            state, byte = g.parameters(["state", "byte"])
            view = g.node("byte_view_literal", bytes=data)
            update = g.node("call", function=step, args=[g.read(state), g.read(byte)])
            fold = g.node("fold_view", view=view, initial=g.integer(-1), state=state, byte=byte, update=update)
            folds.append(fold)
            matches.append(g.binary("equal", fold, g.integer(expected)))
        statements = []
        if other_archive is not None:
            imported = g.node("c_import", symbol="other", signature=dict(params=[], returns="i32"),
                              archive=other_archive)
            call_other = g.node("unsafe_c_call", args=[], **{"import": imported})
            statements.append(g.node("discard", value=call_other))
        bad = g.integer(65)
        second = g.node("if_value", returns="i32", condition=matches[1],
                        when_true=g.integer(0), when_false=bad)
        result = g.node("if_value", returns="i32", condition=matches[0],
                        when_true=second, when_false=g.integer(65))
        entry = g.node("function", name="check", params=[], returns="i32", result=result,
                       body=g.node("block", statements=statements))
        g.node("requirement", targets=[entry], statement="Preserve the empty and one-byte checksums",
               retained=True, exit_code=0)
        g.requests.append(dict(op="set_entry", entry=entry))
        g.commit(self.binary, graph)
        return folds

    def test_archives_can_use_the_host_math_library(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archives = root / "archives"
            archives.mkdir()
            digest = self.make_archive(root, archives, "numeric", """
                #include <math.h>
                int integer_logarithm(int x) {
                    return x > 0 ? (int)log2((double)x) : -1;
                }
            """)
            graph = root / "program.spg.json"
            edits = GraphEdits()
            pin = edits.node("native_archive", name="numeric", sha256=digest)
            signature = {"params": ["i32"], "returns": "i32"}
            imported = edits.node("c_import", symbol="integer_logarithm",
                                  signature=signature, archive={"dependency": pin})
            argument, = edits.parameters(["value"])
            output = edits.node("unsafe_c_call", args=[edits.read(argument)], **{"import": imported})
            function = edits.function("logarithm", [argument], output)
            edits.node("module", name="math", functions=[function], exports=[function])
            export = edits.node("c_export", symbol="logarithm", function=function, signature=signature)
            for value, expected in ((0, -1), (8, 3), (64, 6)):
                edits.node("requirement", targets=[export], statement="Preserve the integer logarithm",
                           inputs=[value], expected_result=expected, retained=True)
            edits.commit(self.binary, graph)

            name = library_name("math")
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
                reply, result = call(self.binary, graph, "deliver", {
                    "revision": 1, "edits": [], "artifact": "dylib", "output": name, "receipt": "summary",
                })
            self.assertFalse(reply["isError"], result)
            self.assertEqual(result["verified_requirements_count"], 3)
            library = ctypes.CDLL(str(root / name))
            logarithm = library.logarithm
            logarithm.argtypes = (ctypes.c_int32,)
            logarithm.restype = ctypes.c_int32
            self.assertEqual(logarithm(1024), 10)

    def test_reserves_file_runtime_symbols(self):
        for symbol in ("mizume_abort", "mizume_file_count_line_keys", "mizume_file_blocks"):
            with self.subTest(symbol=symbol), TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                archives = root / "archives"
                archives.mkdir()
                digest = self.make_archive(root, archives, "provider", f"""
                    int approved_value(void) {{ return 0; }}
                    void {symbol}(void) {{}}
                """)
                graph = root / "program.spg.json"
                edits = GraphEdits()
                pinned = edits.node("native_archive", name="provider", sha256=digest)
                native = edits.node("c_import", symbol="approved_value", archive={"dependency": pinned},
                                    signature=dict(params=[], returns="i32"))
                buffer = edits.node("byte_buffer", name="scratch")
                body = edits.node("block", statements=[buffer])
                result = edits.node("unsafe_c_call", args=[], **{"import": native})
                entered = edits.node("function", name="program", params=[], returns="i32",
                                     body=body, result=result)
                edits.requests.append(dict(op="set_entry", entry=entered))
                edits.commit(self.binary, graph)
                before = graph.read_bytes()
                with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
                    reply, refusal = call(self.binary, graph, "build", dict(output="artifact"))
                self.assertTrue(reply["isError"], refusal)
                self.assertEqual(refusal["diagnostics"][0]["code"], "native_runtime_symbol_conflict")
                self.assertIn(symbol, refusal["diagnostics"][0]["message"])
                self.assertEqual(graph.read_bytes(), before)
                self.assertFalse((root / "artifact").exists())

    def test_view_copy_reserves_archive_symbols_in_libraries_and_observations(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archives = root / "archives"
            archives.mkdir()
            provider = """int approved_value(void) { return 0; }
                int inspect_output(unsigned char *p, unsigned long n) {
                    return n && p[0] == 0 ? 0 : 1;
                }
            """
            clean = self.make_archive(root, archives, "clean", provider)
            definitions = {
                "memmove": "void *memmove(void *p, const void *q, size_t n) { return p; }",
                "memcpy": "void *memcpy(void *p, const void *q, size_t n) { return p; }",
                "memset": "void *memset(void *p, int byte, size_t n) { return p; }",
                "bzero": "void bzero(void *p, size_t n) {}",
            }
            aliases = {symbol: self.make_archive(root, archives, symbol,
                       f"#include <stddef.h>\n{provider}\n{definition}")
                       for symbol, definition in definitions.items()}
            graph = root / "copy.spg.json"
            e = GraphEdits()
            dependency = e.node("native_archive", name="provider", sha256=clean)
            imported = e.node("c_import", symbol="approved_value", archive={"dependency": dependency},
                              signature=dict(params=[], returns="i32"))
            source = e.node("parameter", name="source", ty="byte_view")
            output = e.node("parameter", name="output", ty="byte_output")
            moved = e.node("view_copy", source=e.read(source), output=e.read(output), offset=e.node("size", value=0))
            body = e.node("block", statements=[e.node("discard", value=moved)])
            value = e.node("unsafe_c_call", args=[], **{"import": imported})
            function = e.node("function", name="copy_with_provider", params=[source, output],
                              returns="i32", result=value, body=body)
            e.node("module", name="api", functions=[function], exports=[function])
            e.node("c_export", function=function, symbol="copy_with_provider",
                   signature=dict(params=["const_u8_bytes", "mutable_u8_bytes"], returns="i32"))
            e.node("requirement", statement="Observe both the copy and the neighboring provider",
                   targets=[function], retained=True, expected_result=0,
                   inputs=[[17], dict(output=dict(initial=[123], expected=[17]))])
            target = e.node("byte_buffer", name="target")
            reserve = e.node("append_repeated_byte", buffer=target, count=e.integer(4096), value=e.integer(7))
            literal = e.node("byte_view_literal", bytes=[0] * 4096)
            destination = e.node("buffer_view", buffer=target, writable=True)
            invoke = e.node("call", function=function, args=[literal, destination])
            entry = e.node("function", name="use_copied_literal", params=[], returns="i32", result=invoke,
                           body=e.node("block", statements=[target, reserve]))
            e.requests.append(dict(op="set_entry", entry=entry))
            e.commit(self.binary, graph)

            def check(label, expected=None):
                name = library_name(label)
                executable = f"run-{label}"
                for tool, request in [
                    ("build", dict(artifact="dylib", output=name)),
                    ("build", dict(output=executable)),
                    ("verify", dict(strict=True)),
                ]:
                    reply, found = call(self.binary, graph, tool, request)
                    self.assertEqual(reply["isError"], expected is not None, found)
                    if expected is not None:
                        issue, = found["diagnostics"]
                        self.assertEqual(issue["code"], "native_runtime_symbol_conflict", found)
                        self.assertIn(expected, issue["message"])
                self.assertEqual((root / name).is_file(), expected is None)
                self.assertEqual((root / executable).is_file(), expected is None)

            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
                check("approved")
                for revision, (symbol, pin) in enumerate(aliases.items(), start=1):
                    node = dict(kind="native_archive", name="provider", sha256=pin)
                    reply, changed = call(self.binary, graph, "apply", dict(
                        revision=revision, edits=[dict(op="replace", id=dependency, node=node)]))
                    self.assertFalse(reply["isError"], changed)
                    check(symbol, symbol)

                fixture_graph = root / "fixture.spg.json"
                fixture = GraphEdits()
                provider = fixture.node("native_archive", name="fixture_provider", sha256=clean)
                observe = fixture.node("c_import", symbol="inspect_output", archive={"dependency": provider},
                                       signature=dict(params=["mutable_u8_bytes"], returns="i32"))
                destination = fixture.node("parameter", name="destination", ty="byte_output")
                result = fixture.node("unsafe_c_call", args=[fixture.read(destination)], **{"import": observe})
                function = fixture.function("inspect_fixture", [destination], result)
                fixture.node("module", name="fixture", functions=[function], exports=[function])
                fixture.node("requirement", statement="Protect language-generated output fixture initialization",
                             targets=[function], retained=True, expected_result=0,
                             inputs=[dict(output=dict(initial=[0] * 4096, expected=[0] * 4096))])
                fixture.commit(self.binary, fixture_graph)
                result, evidence = call(self.binary, fixture_graph, "verify", dict(strict=True))
                self.assertFalse(result["isError"], evidence)

                pin = dict(kind="native_archive", name="fixture_provider", sha256=aliases["bzero"])
                result, evidence = call(self.binary, fixture_graph, "apply", dict(revision=1,
                    edits=[dict(op="replace", id=provider, node=pin)]))
                self.assertFalse(result["isError"], evidence)
                result, evidence = call(self.binary, fixture_graph, "verify", dict(strict=True))
                self.assertTrue(result["isError"], evidence)
                diagnostic, = evidence["diagnostics"]
                self.assertEqual(diagnostic["code"], "native_runtime_symbol_conflict")
                self.assertIn("bzero", diagnostic["message"])

    def test_view_comparison_reserves_archive_symbols_in_each_native_artifact(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archives = root / "archives"
            archives.mkdir()
            provider = "int approved_value(void) { return 7; }"
            clean = self.make_archive(root, archives, "clean", provider)
            graph = root / "compare.spg.json"
            e = GraphEdits()
            dependency = e.node("native_archive", name="provider", sha256=clean)
            imported = e.node("c_import", symbol="approved_value", archive={"dependency": dependency},
                              signature=dict(params=[], returns="i32"))
            left = e.node("parameter", name="left", ty="byte_view")
            right = e.node("parameter", name="right", ty="byte_view")
            equal = e.node("view_equal", left=e.read(left), right=e.read(right))
            supplied = e.node("unsafe_c_call", args=[], **{"import": imported})
            value = e.node("if_value", returns="i32", condition=equal,
                           when_true=supplied, when_false=e.integer(1))
            function = e.function("compare_with_provider", [left, right], value)
            entry = e.function("invoke", [], e.node("call", function=function, args=[
                e.node("byte_view_literal", bytes=[0, 17]), e.node("byte_view_literal", bytes=[0, 17]),
            ]))
            e.node("module", name="api", functions=[function, entry], exports=[function])
            e.node("c_export", function=function, symbol="compare_with_provider",
                   signature=dict(params=["const_u8_bytes", "const_u8_bytes"], returns="i32"))
            e.node("requirement", statement="Observe the comparison and the unrelated provider",
                   targets=[function], retained=True, expected_result=7, inputs=[[0, 17], [0, 17]])
            e.requests.append(dict(op="set_entry", entry=entry))
            e.commit(self.binary, graph)

            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
                for tool, request in [
                    ("build", dict(output="run-clean")),
                    ("build", dict(artifact="dylib", output=library_name("clean"))),
                    ("verify", dict(strict=True)),
                ]:
                    reply, report = call(self.binary, graph, tool, request)
                    self.assertFalse(reply["isError"], report)
                result, _, error, _ = run([root / "run-clean"], root, 30)
                self.assertEqual(result, 7, error)

                for revision, symbol in enumerate(("memcmp", "bcmp"), start=1):
                    with self.subTest(symbol=symbol):
                        pin = self.make_archive(root, archives, symbol, f"""
                            #include <stddef.h>
                            {provider}
                            int {symbol}(const void *left, const void *right, size_t n) {{
                                const unsigned char *a = left, *b = right;
                                for (size_t i = 0; i < n; ++i)
                                    if (a[i] != b[i])
                                        return (int)a[i] - (int)b[i];
                                return 0;
                            }}
                        """)
                        node = dict(kind="native_archive", name="provider", sha256=pin)
                        reply, report = call(self.binary, graph, "apply", dict(
                            revision=revision, edits=[dict(op="replace", id=dependency, node=node)]))
                        self.assertFalse(reply["isError"], report)
                        for tool, request in [
                            ("build", dict(output=f"run-{symbol}")),
                            ("build", dict(artifact="dylib", output=library_name(symbol))),
                            ("verify", dict(strict=True)),
                        ]:
                            with self.subTest(tool=tool, request=request):
                                reply, report = call(self.binary, graph, tool, request)
                                self.assertTrue(reply["isError"], report)
                                issue, = report["diagnostics"]
                                self.assertEqual(issue["code"], "native_runtime_symbol_conflict", report)
                                self.assertIn(symbol, issue["message"])
                        self.assertFalse((root / f"run-{symbol}").exists())
                        self.assertFalse((root / library_name(symbol)).exists())

                        unused = root / f"no-comparison-{symbol}.spg.json"
                        e = GraphEdits()
                        archive = e.node("native_archive", name="provider", sha256=pin)
                        imported = e.node("c_import", symbol="approved_value", archive={"dependency": archive},
                                          signature=dict(params=[], returns="i32"))
                        target = e.function("observe_provider", [], e.node("unsafe_c_call", args=[],
                                                                          **{"import": imported}))
                        e.node("module", name="no_comparison", functions=[target], exports=[target])
                        e.node("requirement", statement="Observe the provider without a byte comparison",
                               targets=[target], retained=True, expected_result=7)
                        e.commit(self.binary, unused)
                        reply, report = call(self.binary, unused, "verify", dict(strict=True))
                        self.assertFalse(reply["isError"], report)

    def test_retains_an_artifact_with_host_approved_static_archives(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archives = root / "archives"
            archives.mkdir()
            before = self.make_archive(root, archives, "before", "int approved_step(int x) { return x + 1; }")
            after = self.make_archive(root, archives, "after", """
                int approved_step(int x) { return x + 1; }
                int another_step(int x) { return x + 2; }
            """)
            self.assertNotEqual(before, after)

            graph = root / "program.spg.json"
            edit = GraphEdits()
            pin = dict(kind="native_archive", name="provider", sha256=before)
            archive = edit.node(**pin)
            signature = dict(params=["i32"], returns="i32")
            imported = edit.node("c_import", symbol="approved_step", signature=signature,
                                 archive={"dependency":archive})
            parameter, = edit.parameters(["value"])
            invocation = edit.node("unsafe_c_call", args=[edit.read(parameter)], **{"import":imported})
            function = edit.function("step", [parameter], invocation)
            edit.node("module", name="api", functions=[function], exports=[function])
            boundary = edit.node("c_export", symbol="step", function=function, signature=signature)
            saved = edit.node("requirement", statement="Retain the old result", targets=[boundary],
                              inputs=[40], expected_result=41, retained=True)
            edit.commit(self.binary, graph)
            original = graph.read_bytes()
            (root / "provider.h").write_text("int approved_step(int value);\n")
            (root / "wide.h").write_text("long approved_step(long value);\n")
            git(root, "init", "--quiet")
            git(root, "add", graph.name, "provider.h", "wide.h")
            git(root, "commit", "--quiet", "-m", "Approve the old archive and prototype")
            commit = git(root, "rev-parse", "HEAD").stdout.strip()
            policy = root / "policy.json"
            approvals = dict(format=1, artifact="dylib", preserve_from=commit, native_headers=[dict(
                archive=archive, sha256=after, commit=commit, header="provider.h", files=["provider.h"],
                return_from=[{"export":"step", "import":"approved_step"}],
            )])
            output = root / library_name("approved")
            request = dict(revision=1, output=output.name, edits=[dict(op="replace", id=archive,
                           node=dict(pin, sha256=after))])
            check = dict(request, dry_run=True, retain_preflight=True)
            with release_session(self.binary, graph, policy, MIZUME_NATIVE_ARCHIVES=str(archives)) as call_tool:
                policy.write_text(json.dumps(approvals))
                call_tool(check, code="preflight_retention_unavailable")
                policy.write_text(json.dumps(dict(approvals, retain_native_preflight=True, native_headers=[])))
                call_tool(check, code="invalid_release_policy")

                chosen, = approvals["native_headers"]
                older = dict(chosen, sha256=before, header="wide.h", files=["wide.h"])
                repeated = dict(approvals, retain_native_preflight=True, native_headers=[chosen, chosen])
                policy.write_text(json.dumps(repeated))
                call_tool(check, code="invalid_release_policy")

                policy.write_text(json.dumps(dict(approvals, retain_native_preflight=True,
                                                  native_headers=[older, chosen])))
                call_tool(dict(check, edits=[]), code="c_header_binding_mismatch")
                approved_bytes = policy.read_bytes()
                preview, _ = call_tool(check)
                self.assertTrue(preview["retained_preflight"])
                self.assertIn(saved, preview["verified_requirements"])
                self.assertEqual(preview["native_headers"], [dict(archive=archive, checked_import_symbols=1,
                                                                  checked_export_results=1)])
                self.assertEqual(graph.read_bytes(), original)
                self.assertFalse(output.exists())

                policy.write_bytes(approved_bytes + b"\n")
                call_tool(confirmation(preview), code="release_policy_changed")
                policy.write_bytes(approved_bytes)
                for digest in (before, after):
                    (archives / f"{digest}.a").unlink()
                call_tool(dict(request, expected_preflight_sha256=preview["preflight_sha256"]),
                          code="native_archive_unavailable")
                self.assertEqual(graph.read_bytes(), original)
                self.assertFalse(output.exists())
                accepted, _ = call_tool(confirmation(preview))
                self.assertEqual(accepted["artifact"]["status"], "published")
                self.assertEqual(sha256(output.read_bytes()).hexdigest(), preview["artifact"]["sha256"])
                self.assertEqual(accepted["native_headers"], preview["native_headers"])
                self.assertEqual(accepted["preservation"], preview["preservation"])
                self.assertEqual(json.loads(graph.read_bytes())["nodes"][str(archive)]["sha256"], after)
                self.assertEqual(ctypes.CDLL(str(output)).step(40), 41)

    def test_release_checks_approved_native_headers_for_the_committed_candidate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "app"
            headers = project / "include"
            headers.mkdir(parents=True)
            assets = root / "archives"
            assets.mkdir()
            source = "int approved_step(int value) { return value + 1; }"
            digest = self.make_archive(root, assets, "provider", source)
            graph = project / "program.spg.json"
            e = GraphEdits()
            pin = dict(kind="native_archive", name="provider", sha256=digest)
            archive = e.node(**pin)
            signature = dict(params=["i32"], returns="i32")
            imported = e.node("c_import", symbol="approved_step", signature=signature, archive={"dependency":archive})
            parameter, = e.parameters(["value"])
            body = e.node("unsafe_c_call", args=[e.read(parameter)], **{"import":imported})
            function = e.function("step", [parameter], body)
            e.node("module", name="api", functions=[function], exports=[function])
            boundary = e.node("c_export", symbol="step", function=function, signature=signature)
            e.node("requirement", statement="Check the exported result", targets=[boundary],
                   inputs=[40], expected_result=41, retained=True)
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            (headers / "provider.h").write_text('#include "types.h"\nVendorInt approved_step(VendorInt value);\n')
            types = headers / "types.h"
            types.write_text("typedef int VendorInt;\n")
            git(root, "init", "--quiet")
            git(root, "add", "--", "app/include")
            git(root, "commit", "--quiet", "-m", "Approve the actual header files")
            commit = git(root, "rev-parse", "HEAD").stdout.strip()
            types.write_text("typedef long VendorInt;\n")
            git(root, "add", "--", "app/include")
            git(root, "commit", "--quiet", "-m", "Record an incompatible type")
            wrong_commit = git(root, "rev-parse", "HEAD").stdout.strip()
            policy = root / "policy.json"
            approval = dict(archive=archive, sha256=digest, commit=commit,
                            header="include/provider.h", files=["include/provider.h", "include/types.h"])

            def pin_headers(**overrides):
                policy.write_text(json.dumps(dict(format=1, artifact="dylib",
                                                  native_headers=[dict(approval, **overrides)])))

            update = dict(op="replace", id=archive, node=dict(pin, sha256="0" * 64))
            unrelated = dict(op="insert", node=dict(kind="c_import", symbol="unapproved_step",
                                                     signature=signature, archive=digest))
            output = library_name("checked")
            request = dict(revision=1, output=output, edits=[])
            incidental = root / "unapproved-headers"
            incidental.mkdir()
            (incidental / "types.h").write_text("typedef int VendorInt;\n")
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets), "MIZUME_RELEASE_POLICY":str(policy),
                                         "CPATH":str(incidental), "C_INCLUDE_PATH":str(incidental)}):
                for overrides, edits, code in (
                    ({"commit":wrong_commit}, [], "c_header_binding_mismatch"),
                    ({"files":["include/provider.h"]}, [], "c_header_binding_mismatch"),
                    ({"files":["include/provider.h", "include/absent.h"]}, [], "invalid_native_header_approval"),
                    ({"files":["include/provider.h", "../types.h"]}, [], "invalid_release_policy"),
                    ({}, [unrelated], "unapproved_native_import"),
                    ({}, [update], "unapproved_native_archive"),
                ):
                    pin_headers(**overrides)
                    reply, rejected = call(self.binary, graph, "deliver", dict(request, edits=edits))
                    self.assertTrue(reply["isError"], rejected)
                    self.assertEqual(rejected["diagnostics"][0]["code"], code)
                    self.assertEqual(graph.read_bytes(), before)
                    self.assertFalse((project / output).exists())

                pin_headers()
                reply, accepted = call(self.binary, graph, "deliver", request)
                self.assertFalse(reply["isError"], accepted)
                self.assertEqual(accepted["native_headers"], [dict(archive=archive, checked_import_symbols=1)])
                self.assertEqual(graph.read_bytes(), before)
                self.assertTrue((project / output).is_file())

    def test_release_replays_approved_input_pairs_and_checks_output_bytes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fresh, cached = (
                self.make_archive(root, root, name, f"""
                    #include <stddef.h>
                    static int called;
                    int observe(int value, unsigned char *out, size_t capacity) {{
                        if (!capacity) return 4;
                        out[0] = {reuses} && called && value == 2 ? 99 : value;
                        called = 1;
                        return 0;
                    }}
                """) for name, reuses in (("fresh", 0), ("cached", 1))
            )
            graph = root / "program.spg.json"
            policy = root / "approval.json"
            edits = GraphEdits()
            pin = dict(kind="native_archive", name="provider", sha256=fresh)
            dependency = edits.node(**pin)
            signature = dict(params=["i32", "mutable_u8_bytes"], returns="i32")
            imported = edits.node("c_import", symbol="observe", signature=signature, archive={"dependency": dependency})
            value, = edits.parameters(["value"])
            output = edits.node("parameter", name="output", ty="byte_output")
            returned = edits.node("unsafe_c_call", args=[edits.read(value), edits.read(output)], **{"import": imported})
            function = edits.function("call_observer", [value, output], returned)
            edits.node("module", name="api", functions=[function], exports=[function])
            export = edits.node("c_export", symbol="record_value", function=function, signature=signature)
            examples = [
                edits.node("requirement", statement="Keep the observed byte", targets=[export], retained=True,
                           expected_result=0, inputs=[n, {"output": {"initial": [0], "expected": [n]}}])
                for n in (1, 2, 1)
            ]
            edits.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", "--", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve independent bytes")
            approved = git(root, "rev-parse", "HEAD").stdout.strip()
            before = graph.read_bytes()
            output_name = library_name("accepted")
            request = dict(revision=1, output=output_name, edits=[])

            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(root), "MIZUME_RELEASE_POLICY": str(policy)}):
                for config, code in ((dict(history_independent=[export, export]), "invalid_release_policy"),
                                     (dict(history_independent=[function]), "invalid_history_export")):
                    policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=approved, **config)))
                    reply, rejected = call(self.binary, graph, "deliver", request)
                    self.assertTrue(reply["isError"], rejected)
                    self.assertEqual(rejected["diagnostics"][0]["code"], code)
                policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=approved,
                                                  history_independent=[export])))
                change = [dict(op="replace", id=dependency, node=dict(pin, sha256=cached))]
                reply, rejected = call(self.binary, graph, "deliver", dict(request, edits=change))
                self.assertTrue(reply["isError"], rejected)
                failure, = rejected["diagnostics"]
                self.assertEqual(failure["code"], "native_history_failed")
                self.assertEqual(failure["history_pair"], examples[:2])
                result = failure["function_result"]
                self.assertEqual(result["actual"], result["expected"])
                self.assertIsNotNone(result["outputs"][0]["first_difference"])
                self.assertFalse((root / output_name).exists())
                self.assertEqual(graph.read_bytes(), before)
                reply, accepted = call(self.binary, graph, "deliver", request)
                self.assertFalse(reply["isError"], accepted)
                self.assertEqual(accepted["history_independent"], [dict(export=export, inputs=2, pairs=4)])

    def make_archive(self, root, assets, name, contents):
        source, obj, archive = (root / f"{name}.{suffix}" for suffix in ("c","o","a"))
        source.write_text(contents)
        for command in (["clang","-std=c17","-O2","-fPIC","-c",source,"-o",obj],["ar","-rcs",archive,obj]):
            code, _, error, _ = run(command,root,30)
            self.assertEqual(code,0,error)
        digest = sha256(archive.read_bytes()).hexdigest()
        archive.rename(assets / f"{digest}.a")
        return digest

    def test_a_relocatable_object_is_not_a_static_archive_for_the_current_target(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root / "supplier.c"
            source.write_text("int supplier(void) { return 7; }\n")
            provider = root / "supplier.a"
            if LINUX:
                code, _, error, _ = run(["clang", "-c", source, "-o", provider], root, 30)
                self.assertEqual(code, 0, error)
            else:
                objects = []
                for arch in ("arm64", "x86_64"):
                    compiled = root / f"{arch}.o"
                    code, _, error, _ = run(["clang", "-arch", arch, "-c", source, "-o", compiled], root, 30)
                    self.assertEqual(code, 0, error)
                    objects.append(compiled)
                code, _, error, _ = run(["lipo", "-create", *objects, "-output", provider], root, 30)
                self.assertEqual(code, 0, error)
            digest = sha256(provider.read_bytes()).hexdigest()
            provider.rename(root / f"{digest}.a")
            graph = root / "program.spg.json"
            e = GraphEdits()
            imported = e.node("c_import", symbol="supplier", signature={"params":[],"returns":"i32"},
                              archive=digest)
            function = e.function("read", [], e.node("unsafe_c_call", **{"import":imported,"args":[]}))
            e.node("module", name="api", functions=[function], exports=[function])
            e.node("c_export", symbol="read_value", function=function, arity=0)
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(root)}):
                reply, result = call(self.binary, graph, "build", dict(artifact="dylib", output=library_name("out")))
            self.assertTrue(reply["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], "invalid_native_archive")
            self.assertEqual(graph.read_bytes(), before)
            self.assertFalse((root / library_name("out")).exists())

    def test_header_exports_preserve_exact_types_and_reject_wrong_pointer_roles(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            header = root / "provider.h"
            header.write_text("""
                #include <stddef.h>
                typedef unsigned char Octet;
                typedef unsigned int Word;
                Word fingerprint(Word seed, const Octet *input, size_t bytes);
                Word unordered(Word seed, size_t bytes, const Octet *input);
                Word mutable_input(Word seed, Octet *input, size_t bytes);
                Word renamed(Word seed, const Octet *input, size_t bytes) __asm__("_other");
                static Word internal(Word seed, const Octet *input, size_t bytes);
            """)
            graph = root / "program.spg.json"
            e = GraphEdits()
            seed, = e.parameters(["seed"])
            data = e.node("parameter", name="input", ty="byte_view")
            count = e.node("view_len", view=e.read(data))
            low = e.node("size_low_i32", value=count)
            function = e.function("fingerprint", [seed, data], e.binary("bit_xor", e.read(seed), low))
            e.node("module", name="api", functions=[function], exports=[function])
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            declaration = {"symbol":"fingerprint", "function":function}
            for wrong, code in (("unordered", "invalid_c_export_binding"),
                                ("mutable_input", "invalid_c_export_binding"),
                                ("renamed", "c_header_binding_mismatch"),
                                ("internal", "c_header_binding_mismatch")):
                edit = dict(op="export_c_header", header=header.name,
                            exports=[declaration, dict(symbol=wrong, function=function)])
                reply, refusal = call(self.binary, graph, "apply", dict(revision=1, edits=[edit]))
                self.assertTrue(reply["isError"], refusal)
                self.assertEqual(refusal["diagnostics"][0]["code"], code, refusal)
                self.assertEqual(graph.read_bytes(), before)
            edit = dict(op="export_c_header", header=header.name, exports=[declaration])
            reply, receipt = call(self.binary, graph, "apply", dict(revision=1, edits=[edit]))
            self.assertFalse(reply["isError"], receipt)
            boundary = e.next_id
            self.assertEqual(receipt["refactorings"][0]["declared_exports"],
                             [{"symbol":"fingerprint","id":boundary}])
            state = json.loads(graph.read_bytes())
            self.assertEqual(state["nodes"][str(boundary)]["signature"],
                             {"params":["u32","const_u8_bytes"],"returns":"u32"})
            example = dict(op="insert", node=dict(kind="requirement", statement="Keep both input bits and length",
                           targets=[boundary], inputs=[-1,[32,17]], expected_result=-3, retained=True))
            refresh = dict(edit, exports=[dict(declaration,id=boundary)])
            reply, published = call(self.binary, graph, "deliver", dict(revision=2, edits=[refresh,example],
                                    artifact="dylib", output=library_name("provider")))
            self.assertFalse(reply["isError"], published)
            self.assertEqual(published["refactorings"][0]["declared_exports"],[{"symbol":"fingerprint","id":boundary}])
            self.assertEqual(published["artifact"]["status"],"published")
            native = ctypes.CDLL(str(root / library_name("provider"))).fingerprint
            native.argtypes = (ctypes.c_uint32, ctypes.c_void_p, ctypes.c_size_t)
            native.restype = ctypes.c_uint32
            self.assertEqual(native(0xffffffff,b"AB",2), 0xfffffffd)

    def test_synthesizes_and_retains_ordered_c_byte_pipelines(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            header = root / "pipelines.h"
            declaration = "uint32_t {}(uint32_t, const uint8_t *, size_t, const uint8_t *, size_t);\n"
            header.write_text("#include <stdint.h>\n#include <stddef.h>\n"
                              + "".join(declaration.format(name) for name in ("both", "second", "seed_only"))
                              + "uint32_t mutable(uint32_t, uint8_t *, size_t);\n")
            graph = root / "program.spg.json"
            e = GraphEdits()
            state, octet = e.parameters(["state", "octet"])
            advance = e.binary("add", e.binary("multiply", e.read(state), e.integer(3)), e.read(octet))
            step = e.function("step", [state, octet], advance)
            extend, _, _, _ = e.byte_fold("extend", step)
            e.node("module", name="api", functions=[extend, step], exports=[extend])
            entry = e.node("c_export", symbol="extend", function=extend,
                           signature=dict(params=["u32", "const_u8_bytes"], returns="u32"))
            e.node("requirement", statement="Preserve the original C entry", retained=True,
                   targets=[entry], inputs=[5, [1]], expected_result=16)
            e.commit(self.binary, graph)
            before = graph.read_bytes()

            operation = dict(op="export_c_byte_pipelines", header=header.name,
                             accumulator="extend", retained=True)
            reply, result = call(self.binary, graph, "inspect_c_header",
                                 dict(header=header.name, symbols=["both", "second", "seed_only"]))
            self.assertFalse(reply["isError"], result)
            offer = result["byte_pipeline"]
            self.assertEqual([item["id"] for item in offer["accumulators"]], [extend])
            self.assertEqual(offer["candidate_call"], dict(tool="apply", arguments=dict(
                revision=1, verify=True, receipt="summary", edits=[dict(
                    operation, accumulator=extend,
                    pipelines=[dict(symbol=name) for name in ("both", "second", "seed_only")],
                )])))
            self.assertEqual(graph.read_bytes(), before)
            for spec, code in ((dict(symbol="second", views=[1, 1]), "invalid_pipeline_view"),
                               (dict(symbol="second", views=[2]), "invalid_pipeline_view"),
                               (dict(symbol="mutable"), "invalid_c_byte_pipeline")):
                edits = [dict(operation, pipelines=[dict(symbol="both"), spec])]
                reply, result = call(self.binary, graph, "apply", dict(revision=1, edits=edits))
                self.assertTrue(reply["isError"], result)
                self.assertEqual(result["diagnostics"][0]["code"], code, result)
                self.assertEqual(graph.read_bytes(), before)
            edit = dict(operation, pipelines=[dict(symbol="both"), dict(symbol="second", views=[1]),
                                             dict(symbol="seed_only", views=[])])
            reply, result = call(self.binary, graph, "deliver", dict(revision=1, edits=[edit],
                                 artifact="dylib", output=library_name("pipeline")))
            self.assertFalse(reply["isError"], result)
            exports = result["refactorings"][0]["declared_exports"]
            reply, header_result = call(self.binary, graph, "inspect_c_header",
                                        dict(header=header.name, symbols=["both"]))
            self.assertFalse(reply["isError"], header_result)
            self.assertNotIn("byte_pipeline", header_result)
            lib = ctypes.CDLL(str(root / library_name("pipeline")))
            for name, expected in (("both", 57), ("second", 24), ("seed_only", 5)):
                fn = getattr(lib, name)
                fn.argtypes = (ctypes.c_uint32, ctypes.c_void_p, ctypes.c_size_t,
                               ctypes.c_void_p, ctypes.c_size_t)
                fn.restype = ctypes.c_uint32
                self.assertEqual(fn(5, b"\x01", 1, b"\x09", 1), expected)
            both = exports[0]
            before = graph.read_bytes()
            nodes = json.loads(before)["nodes"]
            wrapper = nodes[str(both["function"])]
            buffer_read = nodes[str(wrapper["result"])]["args"][1]
            fault = dict(op="replace", id=buffer_read, node=dict(kind="read", binding=wrapper["params"][1]))
            reply, result = call(self.binary, graph, "apply", dict(revision=2, edits=[fault]))
            self.assertTrue(reply["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], "delegation_mismatch")
            self.assertEqual(result["diagnostics"][0]["node"], both["requirement"])
            self.assertEqual(graph.read_bytes(), before)

            state = json.loads(graph.read_bytes())
            caller = GraphEdits(revision=state["revision"], next_id=state["next_id"])
            seed, = caller.parameters(["seed"])
            views = [caller.node("parameter", name=name, ty="byte_view") for name in ("first", "second")]
            args = [seed, *views]
            invokes = caller.node("call", function=both["function"], args=[caller.read(arg) for arg in args])
            function = caller.function("existing_caller", args, invokes)
            module = caller.node("module", name="consumer", functions=[function], exports=[function])
            reply, result = call(self.binary, graph, "apply", dict(revision=2, edits=caller.requests[1:]))
            self.assertFalse(reply["isError"], result)
            before = graph.read_bytes()
            policy = json.loads(before)["next_id"]
            edits = [
                dict(op="insert", node=dict(kind="requirement", retained=True, statement="Avoid the old wrapper",
                     targets=[both["function"]], forbid_calls=dict(modules=[module]))),
                dict(op="enforce_call_scope", requirement=policy),
            ]
            reply, result = call(self.binary, graph, "apply", dict(revision=3, edits=edits))
            self.assertTrue(reply["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], "no_equivalent_scope_repair")
            self.assertEqual(graph.read_bytes(), before)

    def test_c_header_binding_resolves_typedefs_and_rolls_back_invalid_groups(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            header = root / "api.h"
            header.write_text("""
                #include <stddef.h>
                typedef unsigned char Octet;
                typedef Octet Data;
                typedef unsigned long Count;
                typedef unsigned int Flag;
                int from_header(const Data *data, Count n, Flag flag);
                int replacement(const Data *data, Count n, Flag flag);
                int another(unsigned int value);
                int variadic(unsigned int first, ...);
                #define alias from_header
            """)
            digest = self.make_archive(root,assets,"header_import","""
                #include "api.h"
                int from_header(const Data *data, Count n, Flag flag) {
                    return n == 2 && flag == (Flag)-1 ? data[1] : -11;
                }
                int another(unsigned int value) { return value == 0; }
                int replacement(const Data *data, Count n, Flag flag) { return from_header(data,n,flag); }
            """)
            graph = root / "program.spg.json"
            e = GraphEdits()
            dependency = e.node("native_archive",name="Provider",sha256=digest)
            e.commit(self.binary,graph)
            before = graph.read_bytes()
            reply, observed = call(self.binary,graph,"inspect_c_header",
                                   {"header":header.name,"symbols":["from_header","another"]})
            self.assertFalse(reply["isError"],observed)
            first, second = observed["prototypes"]
            self.assertEqual(first["symbol"],"from_header")
            self.assertEqual(first["result"]["canonical"],"int")
            self.assertEqual([ty["canonical"] for ty in first["parameters"]],
                             ["const unsigned char *","unsigned long","unsigned int"])
            self.assertEqual(second["parameters"][0]["canonical"],"unsigned int")
            self.assertEqual(graph.read_bytes(),before)
            for request, code in (
                ({"header":header.name,"symbols":["variadic"]},"unsupported_c_prototype"),
                ({"header":header.name,"symbols":["alias"]},"c_header_probe_failed"),
                ({"header":header.name,"symbols":["another","another"]},"invalid_c_symbols"),
                ({"header":"../api.h","symbols":["another"]},"invalid_c_header_path"),
            ):
                reply, refused = call(self.binary,graph,"inspect_c_header",request)
                self.assertTrue(reply["isError"],refused)
                self.assertEqual(refused["diagnostics"][0]["code"],code)

            spec = {"symbol":"from_header","archive":{"dependency":dependency},"arguments":[
                {"kind":"value","parameter":2}, {"kind":"bytes","address":0,"length":1},
            ]}
            wrong = {"symbol":"another","arguments":[{"kind":"bytes","address":0,"length":0}]}
            edit = {"op":"import_c_header","header":header.name,"imports":[spec,wrong]}
            reply, refused = call(self.binary,graph,"apply",{"revision":1,"edits":[edit]})
            self.assertTrue(reply["isError"],refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"invalid_c_binding")
            self.assertEqual(graph.read_bytes(),before)
            reply, accepted = call(self.binary,graph,"apply",{"revision":1,"edits":[dict(edit,imports=[spec])]})
            self.assertFalse(reply["isError"],accepted)
            declarations = accepted["refactorings"][0]["declared_imports"]
            self.assertEqual(declarations,[{"symbol":"from_header","id":e.next_id}])
            binding = declarations[0]["id"]
            snapshot = json.loads(graph.read_bytes())
            imported = snapshot["nodes"][str(binding)]
            self.assertEqual(imported["signature"],{"params":["u32","const_u8_bytes"],"returns":"i32"})
            e = GraphEdits(snapshot["revision"],snapshot["next_id"])
            flag, = e.parameters(["flag"])
            data = e.node("parameter",name="data",ty="byte_view")
            call_native = e.node("unsafe_c_call",args=[e.read(flag),e.read(data)],**{"import":binding})
            function = e.function("caller",[flag,data],call_native)
            e.node("module",name="api",functions=[function],exports=[function])
            case = e.node("requirement",statement="Invoke the declared order",targets=[function],
                          inputs=[-1,[9,21]],expected_result=21,retained=True)
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
                reply, checked = call(self.binary,graph,"apply",dict(revision=snapshot["revision"],
                                                                    edits=e.requests[1:],verify=True))
            self.assertFalse(reply["isError"],checked)
            self.assertEqual(checked["verified_requirements"],[case])
            ready = graph.read_bytes()
            replace = dict(spec,id=binding,symbol="replacement")
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
                reply, refused = call(self.binary,graph,"apply",dict(
                    revision=checked["revision"],edits=[dict(edit,imports=[dict(replace,id=dependency)])],
                ))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual(refused["diagnostics"][0]["code"],"invalid_c_binding_target")
                self.assertEqual(graph.read_bytes(),ready)
                reply, accepted = call(self.binary,graph,"apply",dict(
                    revision=checked["revision"],edits=[dict(edit,imports=[replace])],verify=True,
                ))
            self.assertFalse(reply["isError"],accepted)
            self.assertEqual(accepted["verified_requirements"],[case])
            self.assertEqual(accepted["refactorings"][0]["declared_imports"],[{"symbol":"replacement","id":binding}])
            self.assertEqual(json.loads(graph.read_bytes())["next_id"],json.loads(ready)["next_id"])

    def test_c_header_distinguishes_a_void_handle_from_struct_and_const_pointers(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph = root / "program.spg.json"
            header = root / "api.h"
            header.write_text("""
                typedef void *Handle;
                typedef struct image *Image;
                Handle acquire(void);
                void release(Handle);
                int step(Handle);
                int struct_step(Image);
                int const_step(const void *);
            """)
            edits = GraphEdits()
            handle = edits.node("c_resource", c_tag="void", acquire="acquire", release="release")
            edits.commit(self.binary, graph)
            saved = graph.read_bytes()

            def declare(symbol):
                return dict(revision=1, edits=[dict(op="import_c_header", header=header.name, imports=[dict(
                    symbol=symbol, arguments=[dict(kind="resource", parameter=0, resource=handle)],
                )])])

            for symbol in ("struct_step", "const_step"):
                reply, refusal = call(self.binary, graph, "apply", declare(symbol))
                self.assertTrue(reply["isError"], refusal)
                self.assertEqual(refusal["diagnostics"][0]["code"], "invalid_c_binding")
                self.assertEqual(graph.read_bytes(), saved)
            reply, accepted = call(self.binary, graph, "apply", declare("step"))
            self.assertFalse(reply["isError"], accepted)
            reply, generated = call(self.binary, graph, "build", dict(artifact="c_import_header", output="generated.h"))
            self.assertFalse(reply["isError"], generated)
            declaration = (root / "generated.h").read_text()
            self.assertIn("void * acquire(void);", declaration)
            self.assertIn("void release(void *);", declaration)
            self.assertIn("int32_t step(void *);", declaration)
            self.assertNotIn("struct void", declaration)

    def test_shared_native_archive_updates_all_bindings_in_one_edit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            first, second = (
                self.make_archive(root,assets,f"provider-{v}",f"""
                    int host_first(void) {{ return {v}; }}
                    int host_second(void) {{ return {v} * 10; }}
                """) for v in (1,2)
            )
            graph = root / "program.spg.json"
            e = GraphEdits()
            version = dict(kind="native_archive",name="provider",sha256=first)
            dependency = e.node(**version)
            declarations = [dict(kind="c_import",symbol=symbol,archive={"dependency":dependency},
                                 signature={"params":[],"returns":"i32"})
                            for symbol in ("host_first","host_second")]
            imports = [e.node(**declaration) for declaration in declarations]
            functions = [e.function(f"client_{position}",[],e.node("unsafe_c_call",args=[],**{"import":binding}))
                         for position,binding in enumerate(imports)]
            e.node("module",name="api",functions=functions,exports=functions)
            examples = [
                e.node("requirement",statement="Keep the old imported result",targets=[function],
                       expected_result=expected,retained=True)
                for function,expected in zip(functions,(1,10),strict=True)
            ]
            e.commit(self.binary,graph)
            reply, incoming = call(self.binary, graph, "nodes", dict(incoming_to=dependency, incoming_kind="reference"))
            self.assertFalse(reply["isError"], incoming)
            self.assertEqual(incoming["incoming"]["sources"], [dict(id=binding, kind="reference") for binding in imports])
            before = graph.read_bytes()
            baseline = graph.with_name("base.spg.json")
            baseline.write_bytes(before)
            header = root / "provider.h"
            declarations_in_header = "int host_first(void);\nint host_second(void);\n"
            update = dict(op="update_native_archive", id=dependency, sha256=second, header=header.name)
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
                for invalid_header, code in (
                    ("int host_first(void);\n", "c_header_binding_mismatch"),
                    (declarations_in_header.replace("int host_second", "long host_second"), "c_header_binding_mismatch"),
                    (declarations_in_header.replace("host_second(void);", 'host_second(void) __asm__("different");'),
                     "c_header_binding_mismatch"),
                    (declarations_in_header.replace("host_second(void);", "host_second();"), "unsupported_c_prototype"),
                ):
                    header.write_text(invalid_header)
                    reply, rejected = call(self.binary, graph, "apply", dict(revision=1, edits=[update]))
                    self.assertTrue(reply["isError"], rejected)
                    self.assertEqual(rejected["diagnostics"][0]["code"], code)
                    self.assertEqual(graph.read_bytes(), before)
                header.write_text(declarations_in_header)
                reply, verified = call(self.binary,graph,"verify",{})
                self.assertFalse(reply["isError"],verified)
                self.assertTrue(all(row["passed"] for row in verified["function_checks"]))
                reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=[update],verify=True))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual([row["node"] for row in refused["diagnostics"]],examples)
                self.assertEqual(graph.read_bytes(),before)
                invalid = dict(declarations[0],archive={"dependency":imports[1]})
                reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=[
                    dict(op="replace",id=imports[0],node=invalid),
                ]))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual(refused["diagnostics"][0]["code"],"invalid_native_archive_reference")
                reply, updated = call(self.binary,graph,"apply",dict(revision=1,edits=[update]))
                self.assertFalse(reply["isError"],updated)
                self.assertEqual(updated["refactorings"], [dict(edit=0, native_archive=dependency, checked_import_symbols=2)])
                reply, review = call(self.binary,graph,"review",dict(
                    base=baseline.name,section="prior_examples",example_scope="affected",compare_baseline=True,
                ))
                self.assertFalse(reply["isError"],review)
                self.assertEqual([row["comparison"] for row in review["items"]],["regression","regression"])
                self.assertEqual([row["observation"]["actual"] for row in review["items"]],[2,20])
                for example in examples:
                    reply, evidence = call(self.binary,graph,"review",dict(
                        base=baseline.name,section="impact_path",target=example,
                    ))
                    self.assertFalse(reply["isError"],evidence)
                    self.assertEqual(evidence["items"][0]["after"]["steps"][-1],
                                     {"id":dependency,"name":"provider"})
                architecture = "aarch64" if machine() in ("arm64", "aarch64") else "x86_64"
                target = architecture + ("-unknown-linux-gnu" if LINUX else "-apple-darwin")
                mapped_update = {key: value for key, value in update.items() if key != "sha256"}
                mapped_update["targets"] = {target: second}
                reply, mapped = call(self.binary, graph, "apply", dict(revision=2, edits=[mapped_update]))
                self.assertFalse(reply["isError"], mapped)
                self.assertEqual(mapped["refactorings"][0]["checked_import_symbols"], 2)
                self.assertEqual(json.loads(graph.read_bytes())["nodes"][str(dependency)]["targets"],
                                 {target: second})

    def test_c_import_observes_buffer_length_pointers_and_return_status(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            digest = self.make_archive(root, assets, "measure", """
                #include <stddef.h>
                #include <stdint.h>
                int32_t host_measure(uint8_t *out, size_t *written, const uint8_t *in, size_t *consumed) {
                    if (!in || !out) return -8;
                    if (written == consumed || !*consumed || !*written) return -7;
                    if (in[0] == 119) {
                        *consumed = UINT64_C(4294967301);
                        *written = 0;
                        return 9;
                    }
                    out[0] = in[0];
                    *consumed = *written = 1;
                    return 0;
                }
            """)
            graph = root / "library.spg.json"
            e = GraphEdits()
            status = e.node("record_field", name="status", ty="i32")
            consumed = e.node("record_field", name="consumed", ty="size")
            written = e.node("record_field", name="written", ty="size")
            record = e.node("record_type", name="Counts", fields=[consumed, status, written])
            capture = dict(record=record, returned=status, lengths=[
                dict(parameter=1, field=consumed), dict(parameter=0, field=written),
            ])
            signature = dict(params=["mutable_u8_bytes", "const_u8_bytes"], returns="i32")
            declaration = dict(kind="c_import", symbol="host_measure", signature=signature, archive=digest,
                               result=capture, non_null_empty=[0,1])
            imported = e.node(**declaration)
            outputs = e.node("parameter", name="out", ty="byte_output")
            source = e.node("parameter", name="input", ty="byte_view")
            returned = e.node("unsafe_c_call", **{"import":imported, "args":[e.read(outputs), e.read(source)]})
            function = e.node("function", name="measure", params=[outputs, source], returns={"record":record},
                              body=e.node("block", statements=[]), result=returned)
            e.node("module", name="api", functions=[function], exports=[function])
            requirements = []
            for initial, data, bytes_out, counts in (
                ([48,49], [65,66], [65,49], (0,1,1)),
                ([48,49], [], [48,49], (-7,0,2)),
                ([], [65], [], (-7,1,0)),
                ([48,49], [119], [48,49], (9,4294967301,0)),
            ):
                code, used, size = counts
                requirements.append(e.node(
                    "requirement", statement="Observe the C result and both initialized lengths", targets=[function],
                    inputs=[{"output":{"initial":initial, "expected":bytes_out}}, data],
                    expected_result={"record":record,"fields":{str(status):code,str(consumed):{"size":used},
                                                                str(written):{"size":size}}}, retained=True,
                ))
            e.commit(self.binary, graph)
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
                reply, checked = call(self.binary, graph, "verify", {})
                self.assertFalse(reply["isError"], checked)
                self.assertEqual([row["requirement"] for row in checked["function_checks"] if row["passed"]],
                                 requirements)
                reply, header = call(self.binary, graph, "build", dict(artifact="c_import_header", output="imports.h"))
                self.assertFalse(reply["isError"], header)
                self.assertIn(
                    "int32_t host_measure(uint8_t *, size_t *, const uint8_t *, size_t *);",
                    (root / "imports.h").read_text(),
                )
                before = graph.read_bytes()
                for lengths in (
                    [dict(parameter=0, field=consumed), dict(parameter=0, field=written)],
                    [dict(parameter=1, field=consumed), dict(parameter=0, field=consumed)],
                    [dict(parameter=1, field=consumed), dict(parameter=2, field=written)],
                    [dict(parameter=1, field=status), dict(parameter=0, field=written)],
                ):
                    invalid = dict(declaration, result=dict(capture, lengths=lengths))
                    reply, result = call(self.binary, graph, "apply", dict(revision=1, edits=[
                        dict(op="replace", id=imported, node=invalid),
                    ]))
                    self.assertTrue(reply["isError"], result)
                    self.assertEqual(result["diagnostics"][0]["code"], "invalid_c_import_result")
                    self.assertEqual(graph.read_bytes(), before)
                for positions in ([0,0], [2]):
                    malformed = dict(declaration, non_null_empty=positions)
                    reply, result = call(self.binary, graph, "apply", dict(revision=1, edits=[
                        dict(op="replace", id=imported, node=malformed),
                    ]))
                    self.assertTrue(reply["isError"], result)
                    self.assertEqual(result["diagnostics"][0]["code"], "invalid_c_empty_pointer_policy")
                    self.assertEqual(graph.read_bytes(), before)
                without_policy = dict(declaration, non_null_empty=[])
                reply, applied = call(self.binary, graph, "apply", dict(revision=1, edits=[
                    dict(op="replace", id=imported, node=without_policy),
                ]))
                self.assertFalse(reply["isError"], applied)
                reply, checked = call(self.binary, graph, "verify", {})
                self.assertFalse(reply["isError"], checked)
                self.assertEqual([row["actual"]["fields"][str(status)] for row in checked["function_checks"]],
                                 [0,-8,-8,9])

    def test_c_import_reorders_arguments_and_checks_both_signed_lengths(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            digest = self.make_archive(root,assets,"layout","""
                #include <stddef.h>
                #include <stdint.h>
                int32_t layout_test(const char *source, char *out, int32_t bytes, int32_t want, int32_t capacity) {
                    if (bytes == INT32_MAX && capacity == INT32_MAX && want == 77) return 89;
                    if (bytes != 3 || want != 1 || capacity != 2) return -93;
                    out[0] = source[0];
                    return 13;
                }
                int32_t layout_count(const char *source, char *out, int32_t bytes, size_t *capacity) {
                    if (bytes != 2 || *capacity != 3) return -94;
                    out[0] = source[0];
                    *capacity = 1;
                    return 14;
                }
            """)
            signature = {"params":["const_char_bytes","i32","mutable_char_bytes"],"returns":"i32"}
            arguments = [
                {"part":"address","parameter":0}, {"part":"address","parameter":2},
                {"part":"length","parameter":0,"encoding":"i32"}, {"part":"value","parameter":1},
                {"part":"length","parameter":2,"encoding":"i32"},
            ]
            layout = {"arguments":arguments,"on_overflow":-55}
            declaration = dict(kind="c_import",symbol="layout_test",signature=signature,archive=digest,layout=layout)
            graph = root / "program.spg.json"
            e = GraphEdits()
            imported = e.node(**declaration)
            source = e.node("parameter", name="source", ty="byte_view")
            want, = e.parameters(["wanted"])
            out = e.node("parameter", name="output", ty="byte_output")
            params = [source,want,out]
            result = e.node("unsafe_c_call",args=[e.read(param) for param in params],**{"import":imported})
            function = e.function("test",params,result)
            boundary = e.node("c_export",symbol="call_layout",function=function,signature=signature)
            requirement = e.node("requirement",statement="Route the C arguments by position",targets=[boundary],
                                 inputs=[[27,31,0],1,{"output":{"initial":[0,28],"expected":[27,28]}}],
                                 expected_result=13,retained=True)
            status = e.node("record_field",name="status",ty="i32")
            written = e.node("record_field",name="written",ty="size")
            record = e.node("record_type",name="Count",fields=[written,status])
            capture = {"record":record,"returned":status,"lengths":[{"parameter":1,"field":written}]}
            count_signature = {"params":["const_char_bytes","mutable_char_bytes"],"returns":"i32"}
            count_layout = {"on_overflow":-61,"arguments":[
                {"part":"address","parameter":0},{"part":"address","parameter":1},
                {"part":"length","parameter":0,"encoding":"i32"},{"part":"length","parameter":1},
            ]}
            count_import = dict(kind="c_import",symbol="layout_count",signature=count_signature,archive=digest,
                                layout=count_layout,result=capture)
            counted = e.node(**count_import)
            count_params = [e.node("parameter",name=name,ty=ty) for name,ty in
                            (("data","byte_view"),("out","byte_output"))]
            count_result = e.node("unsafe_c_call",args=[e.read(param) for param in count_params],
                                  **{"import":counted})
            count_function = e.node("function",name="counted",params=count_params,returns={"record":record},
                                    body=e.node("block",statements=[]),result=count_result)
            count_boundary = e.node("c_export",symbol="capture_layout",function=count_function,
                                    signature=count_signature,result=capture)
            count_requirement = e.node("requirement",statement="Capture the in/out count with a narrowed input",
                                        targets=[count_boundary],inputs=[[29,33],{"output":{"initial":[0,9,8],
                                                                                          "expected":[29,9,8]}}],
                                        expected_result={"record":record,"fields":{str(status):14,str(written):{"size":1}}},
                                        retained=True)
            functions = [function,count_function]
            e.node("module",name="api",functions=functions,exports=functions)
            e.commit(self.binary,graph)
            baseline = graph.read_bytes()
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
                reply, verified = call(self.binary,graph,"verify",{})
                self.assertFalse(reply["isError"],verified)
                self.assertEqual([row["requirement"] for row in verified["function_checks"] if row["passed"]],
                                 [requirement,count_requirement])
                for mode, filename in (("c_import_header","imports.h"),("c_header","client.h"),("dylib",library_name("libffi"))):
                    reply, built = call(self.binary,graph,"build",dict(artifact=mode,output=filename))
                    self.assertFalse(reply["isError"],built)
                self.assertIn("int32_t layout_test(const char *, char *, int32_t, int32_t, int32_t);",
                              (root/"imports.h").read_text())
                (root/"main.c").write_text("""
                    #include <sys/mman.h>
                    #include "client.h"
                    int main(void) {
                        const size_t low = INT32_MAX, high = low + 1;
                        char *memory = mmap(0, high, PROT_READ|PROT_WRITE, MIZUME_TEST_MAP_FLAGS, -1, 0);
                        if (memory == MAP_FAILED) return 1;
                        memory[0] = 59;
                        size_t unchanged = 3;
                        int ok = call_layout(memory, low, 77, memory, low) == 89 &&
                                 call_layout(memory, high, 77, memory, low) == -55 &&
                                 call_layout(memory, low, 77, memory, high) == -55 &&
                                 call_layout(memory, high, 77, memory, high) == -55 &&
                                 capture_layout(memory, high, memory, &unchanged) == -61 &&
                                 unchanged == 3 &&
                                 memory[0] == 59;
                        return munmap(memory, high) || !ok;
                    }
                """)
                for command in (["clang","-std=c17",*MMAP_OPTIONS,"-Wall","-Werror","main.c",
                                 "-L.","-lffi",DYNAMIC_RPATH,"-o","client"],[root/"client"]):
                    code, _, error, _ = run(command,root,30)
                    self.assertEqual(code,0,error)
                for malformed in (
                    {"arguments":arguments},
                    {**layout,"on_overflow":{"size":3}},
                    {**layout,"arguments":[*arguments,arguments[0]]},
                    {**layout,"arguments":arguments[:-1]},
                    {**layout,"arguments":[dict(arguments[0],parameter=1),*arguments[1:]]},
                ):
                    edit = dict(op="replace",id=imported,node=dict(declaration,layout=malformed))
                    reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=[edit]))
                    self.assertTrue(reply["isError"],refused)
                    self.assertEqual(refused["diagnostics"][0]["code"],"invalid_c_argument_layout")
                    self.assertEqual(graph.read_bytes(),baseline)
                slots = count_layout["arguments"]
                bad_counts = dict(count_layout,arguments=[*slots[:-1],dict(slots[-1],encoding="i32")])
                edit = dict(op="replace",id=counted,node=dict(count_import,layout=bad_counts))
                reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=[edit]))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual(refused["diagnostics"][0]["code"],"invalid_c_argument_layout")
                self.assertEqual(graph.read_bytes(),baseline)

    def test_pin_selects_the_archive_and_isolates_native_examples(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()

            def library(extra):
                return self.make_archive(root,assets,f"host-{extra}","#include <stdint.h>\n"
                    f"int32_t host_count(int32_t value) {{ static int calls; return value + ++calls + {extra}; }}\n")

            first, second = library(0), library(1)
            graph = root / "program.spg.json"
            e = GraphEdits()
            signature = dict(params=["i32"],returns="i32")
            imported = dict(kind="c_import",symbol="host_count",signature=signature,archive=first)
            binding = e.node(**imported)
            parameter, = e.parameters(["value"])
            result = e.node("unsafe_c_call", **{"import":binding,"args":[e.read(parameter)]})
            wrapper = e.function("counter", [parameter], result)
            e.node("c_export",symbol="counter",function=wrapper,signature=signature)
            e.node("module",name="api",functions=[wrapper],exports=[wrapper])
            requirements = [e.node("requirement",statement=f"First call on input {n}", targets=[wrapper],
                                   expected_result=n+1,inputs=[n],retained=True) for n in (0,5)]
            e.commit(self.binary,graph)
            baseline = graph.with_name("baseline.spg.json")
            original = graph.read_bytes()
            baseline.write_bytes(original)
            git(root, "init", "--quiet")
            git(root, "add", "--", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve the pinned archive")
            approval = git(root, "rev-parse", "HEAD").stdout.strip()

            env = {"MIZUME_NATIVE_ARCHIVES":str(assets)}
            with patch.dict(os.environ,env):
                _, events, reports = exchange(self.binary,graph,[("verify",dict(reuse=True))]*2)
                self.assertTrue(all(not e["result"]["isError"] for e in events),reports)
                self.assertEqual([r["reused_function_checks"] for r in reports],[0,0])
                expected = [(r, value) for r,value in zip(requirements,(1,6),strict=True)]
                for report in reports:
                    checked = report["function_checks"]
                    self.assertTrue(all(row["passed"] for row in checked),report)
                    self.assertEqual([(r["requirement"],r["actual"]) for r in checked],expected)
                reply, linked = call(self.binary,graph,"build",dict(artifact="dylib",output=library_name("linked")))
                self.assertFalse(reply["isError"],linked)
                self.assertTrue((root/library_name("linked")).is_file())
                exports = exported_symbols(root / library_name("linked"))
                self.assertEqual(exports, {"counter"})

                for change, diagnostic in ((dict(symbol="missing_count"),"missing_native_symbol"),
                                           (dict(archive="../host.a"),"invalid_archive_digest")):
                    edit = dict(op="replace",id=binding,node={**imported,**change})
                    reply, report = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[edit]))
                    self.assertTrue(reply["isError"],report)
                    self.assertEqual(report["diagnostics"][0]["code"],diagnostic)
                    self.assertEqual(graph.read_bytes(),original)

                asset = assets / f"{first}.a"
                content = asset.read_bytes()
                asset.write_bytes(content+b"changed")
                reply, invalid = call(self.binary,graph,"verify",{})
                self.assertTrue(reply["isError"],invalid)
                self.assertEqual(invalid["diagnostics"][0]["code"],"native_archive_digest_mismatch")
                asset.write_bytes(content)

                edit = dict(op="replace",id=binding,node=dict(imported,archive=second))
                reply, refused = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[edit]))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual({d["node"] for d in refused["diagnostics"]},set(requirements))
                self.assertEqual(graph.read_bytes(),original)
                reply, committed = call(self.binary,graph,"apply",dict(revision=1,edits=[edit]))
                self.assertFalse(reply["isError"],committed)
                reply, reviewed = call(self.binary,graph,"review",dict(base=baseline.name,section="prior_summary",
                                       example_scope="affected",compare_baseline=True))
                self.assertFalse(reply["isError"],reviewed)
                self.assertEqual(reviewed["baseline_comparison"]["regression"],2)
                self.assertEqual([row["baseline"]["observation"]["actual"] for row in reviewed["items"]],[1,6])
                self.assertEqual([row["observation"]["actual"] for row in reviewed["items"]],[2,7])
                request = dict(base_commit=approval, section="prior_summary", example_scope="affected",
                               compare_baseline=True, reuse=True)
                _, events, reports = exchange(self.binary, graph, [("review", request)] * 2)
                self.assertTrue(all(not event["result"]["isError"] for event in events), reports)
                self.assertEqual(reports[0], reports[1])
                self.assertEqual(reports[1]["reused_native_examples"], {"baseline": 0, "candidate": 0})
                self.assertEqual(reports[1]["baseline_comparison"]["regression"], 2)

            with patch.dict(os.environ,{"MIZUME_NATIVE_ARCHIVES":"relative"}):
                reply, unavailable = call(self.binary,graph,"verify",{})
                self.assertTrue(reply["isError"],unavailable)
                self.assertEqual(unavailable["diagnostics"][0]["code"],"native_archives_unavailable")

    def test_deliver_links_and_checks_a_pinned_executable(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            first, second = [self.make_archive(root,assets,f"host-{n}",f"int step(int arg) {{ return arg + {n}; }}\n")
                             for n in (1,2)]
            graph = root / "application.spg.json"
            e = GraphEdits()
            signature = dict(params=["i32"],returns="i32")
            imported = dict(kind="c_import",symbol="step",signature=signature,archive=first)
            binding = e.node(**imported)
            parameter, = e.parameters(["value"])
            result = e.node("unsafe_c_call", **{"import":binding,"args":[e.read(parameter)]})
            entry = e.function("run", [parameter], result)
            e.requests.append(dict(op="set_entry",entry=entry))
            e.commit(self.binary,graph)

            with patch.dict(os.environ,{"MIZUME_NATIVE_ARCHIVES":str(assets)}):
                example = dict(kind="requirement",statement="Run the first version",targets=[entry],
                               inputs=[41],exit_code=42,retained=True)
                reply, ready = call(self.binary,graph,"deliver",dict(revision=1,output="run",
                                    edits=[dict(op="insert",node=example)]))
                self.assertFalse(reply["isError"],ready)
                self.assertEqual(ready["artifact"]["status"],"published")
                self.assertEqual(run([root/"run","41"],root,30)[0],42)
                before = graph.read_bytes()
                graph.with_name("previous.spg.json").write_bytes(before)

                _, events, reports = exchange(self.binary,graph,[("verify",dict(reuse=True))]*2)
                self.assertTrue(all(not e["result"]["isError"] for e in events),reports)
                self.assertEqual([r["reused_executable_checks"] for r in reports],[0,0])

                edit = dict(op="replace",id=binding,node=dict(imported,archive=second))
                reply, failed = call(self.binary,graph,"deliver",dict(revision=2,output="unverified",edits=[edit]))
                self.assertTrue(reply["isError"],failed)
                self.assertEqual(failed["diagnostics"][0]["code"],"acceptance_failed")
                self.assertEqual(graph.read_bytes(),before)
                self.assertFalse((root/"unverified").exists())
                reply, staged = call(self.binary,graph,"apply",dict(revision=2,edits=[edit]))
                self.assertFalse(reply["isError"],staged)
                reply, compared = call(self.binary,graph,"review",dict(base="previous.spg.json",section="prior_summary",
                                       example_scope="affected",compare_baseline=True))
                self.assertFalse(reply["isError"],compared)
                self.assertEqual(compared["baseline_comparison"]["regression"],1)
                item, = compared["items"]
                self.assertEqual(item["baseline"]["executable"]["execution"]["code"],42)
                self.assertEqual(item["executable"]["execution"]["code"],43)

    def test_archive_initialization_is_scoped_to_its_direct_target(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            digest = self.make_archive(root, assets, "startup", """
                #include <stdlib.h>
                __attribute__((constructor)) static void initialize(void) { _Exit(73); }
                int step(int arg) { return arg; }
            """)
            other_digest = self.make_archive(root, assets, "other", "int other(int arg) { return arg + 1; }")
            graph = root / "program.spg.json"
            e = GraphEdits()
            x, = e.parameters(["x"])
            left = e.function("left", [x], e.read(x))
            y, = e.parameters(["y"])
            right_result = e.read(y)
            right = e.function("right", [y], right_result)
            flag = e.node("parameter", name="mode", ty="bool")
            z, = e.parameters(["z"])
            wrapper = e.function("dispatch", [flag, z], e.node("hole", ty="i32"))
            e.node("module", name="api", functions=[left, right, wrapper], exports=[left, right, wrapper])
            policy = e.node("requirement", statement="Keep dispatch routing", targets=[wrapper],
                            retained=True, delegation=dict(flag=flag, when_false=left, when_true=right))
            examples = [e.node("requirement", statement=f"Return input in mode {mode}", targets=[wrapper],
                               retained=True, inputs=[mode, 11], expected_result=11) for mode in (False, True)]
            direct = e.node("requirement", statement="Return the input directly", targets=[left],
                            retained=True, inputs=[11], expected_result=11)
            e.commit(self.binary, graph)
            reply, installed = call(self.binary, graph, "apply", dict(revision=1, edits=[
                dict(op="implement_delegation", requirement=policy),
            ]))
            self.assertFalse(reply["isError"], installed)
            git(root, "init", "--quiet")
            git(root, "add", "--", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve working dispatch")
            approval = git(root, "rev-parse", "HEAD").stdout.strip()
            snapshot = json.loads(graph.read_bytes())
            edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
            imported = edits.node("c_import", symbol="step",
                                  signature=dict(params=["i32"], returns="i32"), archive=digest)
            argument = edits.read(y)
            edits.requests.append(dict(op="replace", id=right_result,
                                       node={"kind":"unsafe_c_call", "import":imported, "args":[argument]}))
            other = edits.node("c_import", symbol="other",
                               signature=dict(params=["i32"], returns="i32"), archive=other_digest)
            q, = edits.parameters(["input"])
            call_other = edits.node("unsafe_c_call", **{"import":other, "args":[edits.read(q)]})
            healthy = edits.function("independent_import", [q], call_other)
            edits.node("module", name="independent", functions=[healthy], exports=[healthy])
            uses_other = edits.node("requirement", statement="Keep the second archive's result", targets=[healthy],
                                    retained=True, inputs=[11], expected_result=12)

            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
                verify = ("verify", dict(reuse=True))
                apply = ("apply", dict(revision=snapshot["revision"], edits=edits.requests[1:]))
                _, events, reports = exchange(self.binary, graph, [verify, apply, verify, verify, ("verify", {})])
                self.assertTrue(all(not event["result"]["isError"] for event in events), reports)
                self.assertTrue(all(row["passed"] for row in reports[0]["function_checks"]))
                self.assertEqual([r["reused_function_checks"] for r in reports[2:4]], [1, 1])
                checked = reports[4]["function_checks"]
                self.assertEqual([row["requirement"] for row in checked if row["passed"]], [direct, uses_other])
                self.assertEqual([row["requirement"] for row in checked if not row["passed"]], examples)
                self.assertEqual([row["execution"]["code"] for row in checked if not row["passed"]], [73, 73])
                self.assertTrue(all(report["function_checks"] == checked for report in reports[2:4]))

                reply, reviewed = call(self.binary, graph, "review", dict(
                    base_commit=approval, section="prior_summary", example_scope="affected", compare_baseline=True,
                ))
                self.assertFalse(reply["isError"], reviewed)
                self.assertNotIn("unchanged_dispatch_examples", reviewed["example_scope"])
                self.assertEqual(reviewed["baseline_comparison"]["candidate_unchecked"], 2)
                self.assertEqual([row["id"] for row in reviewed["items"]], examples)
                self.assertEqual([row["observation"]["execution"]["code"] for row in reviewed["items"]], [73, 73])

                reply, removed = call(self.binary, graph, "apply", dict(revision=snapshot["revision"] + 1, edits=[
                    dict(op="set_requirement_retained", id=examples[1], retained=False),
                    dict(op="remove", id=examples[1]),
                ]))
                self.assertFalse(reply["isError"], removed)
                reply, single_branch = call(self.binary, graph, "verify", {})
                self.assertFalse(reply["isError"], single_branch)
                row = next(row for row in single_branch["function_checks"] if row["requirement"] == examples[0])
                self.assertEqual(row["execution"]["code"], 73)

    def test_review_includes_other_exports_with_a_changed_startup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            digest = self.make_archive(root, assets, "startup", """
                #include <stdlib.h>
                __attribute__((constructor)) static void initialize(void) { _Exit(74); }
                int host_step(int arg) { return arg; }
            """)
            graph = root / "program.spg.json"
            e = GraphEdits()
            a, b = e.parameters(["value", "value"])
            original = e.read(b)
            first = e.function("safe", [a], e.read(a))
            second = e.function("other", [b], original)
            safe = e.node("c_export", symbol="safe_api", function=first, arity=1)
            other = e.node("c_export", symbol="other_api", function=second, arity=1)
            e.node("module", name="api", functions=[first, second], exports=[first, second])
            examples = [e.node("requirement", statement=f"Keep return value from {target}", targets=[target],
                               retained=True, inputs=[17], expected_result=17) for target in (safe, other)]
            direct = e.node("requirement", statement="Call the independent function directly",
                            targets=[first], retained=True, inputs=[17], expected_result=17)
            e.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", "--", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve both exported functions")
            approval = git(root, "rev-parse", "HEAD").stdout.strip()
            snapshot = json.loads(graph.read_bytes())
            edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
            imported = edits.node("c_import", symbol="host_step",
                                  signature=dict(params=["i32"], returns="i32"), archive=digest)
            argument = edits.read(b)
            edits.requests.append(dict(op="replace", id=original,
                                       node={"kind":"unsafe_c_call", "import":imported, "args":[argument]}))
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
                reply, changed = call(self.binary, graph, "apply", dict(revision=1, edits=edits.requests[1:]))
                self.assertFalse(reply["isError"], changed)
                query = dict(base_commit=approval, section="prior_examples", example_scope="affected",
                             compare_baseline=True)
                reply, review = call(self.binary, graph, "review", query)
                self.assertFalse(reply["isError"], review)
                self.assertEqual(review["example_scope"]["selected"], 2)
                self.assertEqual(review["example_scope"]["shared_library_examples"], 1)
                self.assertEqual([row["id"] for row in review["items"]], examples)
                for row in review["items"]:
                    self.assertEqual(row["baseline"]["status"], "passed")
                    self.assertEqual(row["observation"]["execution"]["code"], 74)
                    self.assertEqual(row["comparison"], "candidate_unchecked")
                reply, preservation = call(self.binary, graph, "review", dict(base_commit=approval, section="preservation"))
                self.assertFalse(reply["isError"], preservation)
                checks = preservation["preservation"]
                self.assertEqual(checks["status"], "needs_review")
                self.assertEqual(checks["baseline_comparison"]["candidate_unchecked"], 2)
                self.assertEqual(checks["shared_library_examples"], 1)
                reply, all_cases = call(self.binary, graph, "verify", {})
                self.assertFalse(reply["isError"], all_cases)
                self.assertEqual([row["requirement"] for row in all_cases["function_checks"] if row["passed"]],
                                 [direct])

    def test_paired_review_shares_only_completed_unchanged_direct_slices(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            trace = root / "trace"
            digest = self.make_archive(root, assets, "counting", """
                #include <stdio.h>
                #include <stdlib.h>
                int count_once(void) {
                    const char *trace = getenv("MIZUME_TEST_TRACE");
                    if (!trace) return -1;
                    FILE *file = fopen(trace, "a");
                    if (!file) return -1;
                    int ok = fputc('x', file) != EOF;
                    return fclose(file) == 0 && ok ? 42 : -1;
                }
            """)
            graph = root / "program.spg.json"
            e = GraphEdits()
            dependency = e.function("dependency", [], e.integer(7))
            pure = e.function("pure", [], e.node("call", function=dependency, args=[]))
            edited = e.integer(6)
            modified = e.function("modified", [], edited)
            imported = e.node("c_import", symbol="count_once", archive=digest,
                              signature={"params":[],"returns":"i32"})
            foreign = e.function("foreign", [], e.node("unsafe_c_call", **{"import":imported,"args":[]}))
            exports = [pure,modified,foreign]
            e.node("module",name="test",functions=[dependency,*exports],exports=exports)
            criteria = {}
            for target, value in ((pure,7),(modified,6),(foreign,42)):
                requirement = dict(kind="requirement",statement="Original notes",targets=[target],
                                   expected_result=value,retained=True)
                criteria[e.node(**requirement)] = requirement
            e.commit(self.binary, graph)
            baseline = graph.with_name("base.spg.json")
            baseline.write_bytes(graph.read_bytes())
            edits = [dict(op="replace",id=edited,node=dict(kind="i32",value=9))]
            for identifier, requirement in criteria.items():
                edits += [dict(op="set_requirement_retained",id=identifier,retained=False),
                          dict(op="replace",id=identifier,node=dict(requirement,statement="Updated notes"))]
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets), "MIZUME_TEST_TRACE":str(trace)}):
                reply, applied = call(self.binary, graph, "apply", dict(revision=1,edits=edits))
                self.assertFalse(reply["isError"], applied)
                request = dict(base=baseline.name,section="prior_examples",compare_baseline=True)
                for _ in range(2):
                    reply, result = call(self.binary, graph, "review", request)
                    self.assertFalse(reply["isError"], result)
                    self.assertEqual(result["shared_function_examples"], 1, result)
                    self.assertEqual([row["comparison"] for row in result["items"]],
                                     ["passes_in_both","regression","passes_in_both"])
                    self.assertEqual([row["id"] for row in result["items"] if row.get("baseline_shared")],
                                     [next(iter(criteria))])
                self.assertEqual(trace.read_text(), "xxxx")

    def test_c_resource_capture_is_typed_and_preserves_the_value_when_unavailable(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            digest = self.make_archive(root, root, "completion", """
                #include <stddef.h>
                struct context { size_t result; };
                static struct context value = { (size_t)1 << 34 };
                struct context *open_context(int available) { return available ? &value : NULL; }
                size_t close_context(struct context *context) { return context->result; }
            """)
            graph = root / "program.spg.json"
            e = GraphEdits()
            acquire = dict(kind="c_resource", c_tag="context", acquire="open_context", acquire_params=["i32"],
                           release="close_context", release_returns="size", require_release_result=True, archive=digest)
            resource = e.node(**acquire)
            available, = e.parameters(["available"])
            ro = e.node("parameter", name="read_only", ty="size")
            status = e.node("let", name="status", ty="size", value=e.node("size", value=99))
            wrong = e.node("let", name="wrong", ty="i32", value=e.integer(0))
            inner = e.node("let", name="inner", ty="size", value=e.node("size", value=0))
            scoped = dict(kind="with_c_resource", resource=resource, args=[e.read(available)],
                          body=e.node("block", statements=[inner]), on_unavailable=e.node("block", statements=[]),
                          release_result=status)
            scope = e.node(**scoped)
            function = e.node("function", name="complete", params=[available, ro], returns="size", result=e.read(status),
                              body=e.node("block", statements=[status, wrong, scope]))
            e.node("module", name="api", functions=[function], exports=[function])
            boundary = e.node("c_export", symbol="completed", function=function,
                              signature=dict(params=["i32", "size"], returns="size"))
            checks = [e.node("requirement", statement="Distinguish acquisition and completion", targets=[boundary],
                             retained=True, expected_result={"size": value}, inputs=[available, {"size": 8}])
                      for available, value in ((0, 99), (1, 1 << 34))]
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(root)}):
                for binding in (ro, wrong, inner):
                    reply, rejected = call(self.binary, graph, "apply", dict(revision=1, edits=[
                        dict(op="replace", id=scope, node=dict(scoped, release_result=binding)),
                    ]))
                    self.assertTrue(reply["isError"], rejected)
                    self.assertEqual(rejected["diagnostics"][0]["code"], "invalid_c_release_result")
                    self.assertEqual(graph.read_bytes(), before)
                reply, verified = call(self.binary, graph, "deliver", dict(revision=1, edits=[], artifact="dylib",
                                                                           output=library_name("status")))
                self.assertFalse(reply["isError"], verified)
                self.assertEqual(verified["verified_requirements"], checks)

    def test_declared_resource_invalidation_survives_header_refresh_and_reaches_callers(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            provider = """
                struct pool { int active; };
                static struct pool state;
                static int ticks;
                struct pool *open_pool(void) { state.active = 1; return &state; }
                void close_pool(struct pool *pool) { pool->active = 0; }
                int poll_pool(void) { ticks = state.active ? -1 : ticks + 1; return 0; }
                int pool_ticks(void) { return ticks; }
                int peek_pool(void) { return ticks; }
                int peek_active_pool(struct pool *pool) { return poll_pool(); }
            """
            digest = self.make_archive(root, root, "pool", provider)
            newer = self.make_archive(root, root, "next_pool", provider.replace(
                "ticks = state.active ? -1 : ticks + 1", "++ticks",
            ))
            header = root / "pool.h"
            header.write_text("""
                struct pool;
                struct pool *open_pool(void);
                void close_pool(struct pool *);
                int poll_pool(void);
                int pool_ticks(void);
                int peek_pool(void);
                int peek_active_pool(struct pool *);
            """)
            graph = root / "program.spg.json"
            e = GraphEdits()
            dependency = e.node("native_archive", name="pool", sha256=digest)
            archive = {"dependency": dependency}
            pool = e.node("c_resource", c_tag="pool", acquire="open_pool", release="close_pool", archive=archive)
            poll = e.node("c_import", symbol="poll_pool", archive=archive, invalidates=[pool],
                          signature=dict(params=[], returns="i32"))
            stats = e.node("c_import", symbol="pool_ticks", archive=archive,
                           signature=dict(params=[], returns="i32"))
            operation = e.node("unsafe_c_call", args=[], **{"import": poll})
            worker = e.function("worker", [], operation)
            relay = e.function("relay", [], e.node("call", function=worker, args=[]))
            iteration = e.node("call", function=relay, args=[])
            run_poll = e.node("let", name="poll", ty="i32", value=iteration)
            inner = e.node("block", statements=[])
            scope = e.node("with_c_resource", resource=pool, args=[], body=inner,
                           on_unavailable=e.node("block", statements=[]))
            outer = e.node("block", statements=[scope, run_poll])
            result = e.node("unsafe_c_call", args=[], **{"import": stats})
            entry = e.node("function", name="main", params=[], body=outer, returns="i32", result=result)
            e.node("module", name="app", functions=[entry, relay, worker], exports=[entry])
            e.requests.append(dict(op="set_entry", entry=entry))
            example = e.node("requirement", retained=True, statement="Poll once after the pool closes",
                             targets=[entry], exit_code=1, inputs=[])
            e.commit(self.binary, graph)

            rebound = dict(op="import_c_header", header=header.name, imports=[
                dict(id=poll, symbol="poll_pool", archive=archive, arguments=[]),
            ])
            reply, applied = call(self.binary, graph, "apply", dict(revision=1, edits=[rebound]))
            self.assertFalse(reply["isError"], applied)
            original = graph.read_bytes()
            nodes = json.loads(original)["nodes"]
            poll_node = nodes[str(poll)]
            self.assertEqual(poll_node["invalidates"], [pool])
            for target, node in (
                (poll, {key: value for key, value in poll_node.items() if key != "invalidates"}),
                (poll, dict(poll_node, symbol="peek_pool")),
                (dependency, dict(nodes[str(dependency)], sha256=newer)),
            ):
                raw_replace = dict(op="replace", id=target, node=node)
                reply, rejected = call(self.binary, graph, "apply", dict(revision=2, edits=[raw_replace]))
                self.assertTrue(reply["isError"], rejected)
                [issue] = rejected["diagnostics"]
                self.assertEqual((issue["code"], issue["node"]), ("c_import_invalidation_unconfirmed", poll))
                self.assertEqual(graph.read_bytes(), original)
            for resources in ([pool, pool], [entry]):
                invalid_import = dict(rebound["imports"][0], invalidates=resources)
                invalid = dict(rebound, imports=[invalid_import])
                reply, rejected = call(self.binary, graph, "apply", dict(revision=2, edits=[invalid]))
                self.assertTrue(reply["isError"], rejected)
                [issue] = rejected["diagnostics"]
                self.assertEqual((issue["code"], issue["node"]), ("invalid_c_resource_invalidation", poll))
                self.assertEqual(graph.read_bytes(), original)

            different_symbol = dict(rebound, imports=[dict(rebound["imports"][0], symbol="peek_pool")])
            reply, rejected = call(self.binary, graph, "apply", dict(revision=2, edits=[different_symbol]))
            self.assertTrue(reply["isError"], rejected)
            [issue] = rejected["diagnostics"]
            self.assertEqual((issue["code"], issue["node"]), ("c_import_invalidation_unconfirmed", poll))
            self.assertEqual(graph.read_bytes(), original)

            enter_scope = [
                dict(op="replace", id=outer, node=dict(kind="block", statements=[scope])),
                dict(op="replace", id=inner, node=dict(kind="block", statements=[run_poll])),
            ]
            direct = dict(op="replace", id=iteration,
                          node=dict(kind="unsafe_c_call", args=[], **{"import": poll}))
            for edits, source in ((enter_scope, operation), ([*enter_scope, direct], iteration)):
                reply, rejected = call(self.binary, graph, "apply", dict(revision=2, edits=edits))
                self.assertTrue(reply["isError"], rejected)
                [issue] = rejected["diagnostics"]
                self.assertEqual(issue["code"], "active_c_resource_invalidated")
                self.assertEqual(issue["node"], iteration)
                self.assertEqual(issue["resource_invalidation"],
                                 {"resource": pool, "scope": scope, "operation": source})
                self.assertEqual(graph.read_bytes(), original)

            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(root)}):
                reply, delivered = call(self.binary, graph, "deliver", dict(revision=2, edits=[], output="app"))
            self.assertFalse(reply["isError"], delivered)
            self.assertEqual(delivered["verified_requirements"], [example])
            code, output, error, _ = run([root / "app"], cwd=root, timeout=5)
            self.assertEqual(code, 1, (output, error))

            upgrade = dict(op="update_native_archive", id=dependency, sha256=newer, header=header.name)
            same_effect = {"import": poll, "invalidates": [pool]}
            for edit, code, at in (
                (upgrade, "c_import_invalidation_unconfirmed", poll),
                (dict(upgrade, import_invalidations=[{"import": pool, "invalidates": [pool]}]),
                 "invalid_native_archive_invalidation", pool),
                (dict(upgrade, import_invalidations=[same_effect, same_effect]),
                 "invalid_native_archive_invalidation", poll),
            ):
                reply, rejected = call(self.binary, graph, "apply", dict(revision=2, edits=[edit]))
                self.assertTrue(reply["isError"], rejected)
                [issue] = rejected["diagnostics"]
                self.assertEqual((issue["code"], issue["node"]), (code, at))
                self.assertEqual(graph.read_bytes(), original)

            reply, updated = call(self.binary, graph, "apply", dict(
                revision=2, edits=[dict(upgrade, import_invalidations=[same_effect])]))
            self.assertFalse(reply["isError"], updated)
            self.assertEqual(json.loads(graph.read_bytes())["nodes"][str(poll)]["invalidates"], [pool])

            clear_effect = dict(upgrade, import_invalidations=[{"import": poll, "invalidates": []}])
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(root)}):
                reply, delivered = call(self.binary, graph, "deliver", dict(
                    revision=3, edits=[clear_effect, *enter_scope], output="upgraded"))
                self.assertFalse(reply["isError"], delivered)
                self.assertEqual(delivered["verified_requirements"], [example])
            saved = graph.read_bytes()
            self.assertNotIn("invalidates", json.loads(saved)["nodes"][str(poll)])
            restore = dict(upgrade, sha256=digest, import_invalidations=[same_effect])
            reply, rejected = call(self.binary, graph, "apply", dict(revision=4, edits=[restore]))
            self.assertTrue(reply["isError"], rejected)
            self.assertEqual(rejected["diagnostics"][0]["code"], "active_c_resource_invalidated")
            self.assertEqual(graph.read_bytes(), saved)

            borrowed_poll = dict(kind="c_import", symbol="peek_active_pool", invalidates=[pool],
                                 borrow=dict(resource=pool, argument=0),
                                 signature=dict(params=[], returns="i32"))
            reply, applied = call(self.binary, graph, "apply",
                                  dict(revision=4, edits=[dict(op="insert", node=borrowed_poll)]))
            self.assertFalse(reply["isError"], applied)
            [borrowed] = applied["inserted"]
            borrowed_id = borrowed["id"]
            original = graph.read_bytes()
            resource = json.loads(original)["nodes"][str(pool)]
            reply, rejected = call(self.binary, graph, "apply", dict(
                revision=5, edits=[dict(op="replace", id=pool, node=dict(resource, archive=digest))],
            ))
            self.assertTrue(reply["isError"], rejected)
            [issue] = rejected["diagnostics"]
            self.assertEqual((issue["code"], issue["node"]), ("c_import_invalidation_unconfirmed", borrowed_id))
            self.assertEqual(graph.read_bytes(), original)

    def test_scoped_c_resources_release_in_order_and_never_lend_a_null_handle(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            trace = root / "trace"
            digest = self.make_archive(root, assets, "resources", """
                #include <stdint.h>
                #include <stdio.h>
                #include <stdlib.h>
                struct context { int32_t ordinal; };
                static int depth;
                static struct context *active[2];
                static void mark(int value) {
                    const char *path = getenv("MIZUME_TEST_TRACE");
                    if (!path) return;
                    FILE *file = fopen(path, "a");
                    if (!file) return;
                    fputc(value, file);
                    fclose(file);
                }
                struct context *acquire_context(int32_t number, size_t length) {
                    if (depth == 2 || (number != 7 && number != -7) || length != 1) {
                        mark('!');
                        return NULL;
                    }
                    struct context *handle = malloc(sizeof(*handle));
                    if (!handle) return NULL;
                    active[depth++] = handle;
                    handle->ordinal = depth;
                    mark('A' + depth - 1);
                    return handle;
                }
                size_t release_context(struct context *handle) {
                    if (!depth || active[depth-1] != handle) { mark('!'); return 1; }
                    mark('a' + --depth);
                    free(handle);
                    return 0;
                }
                struct context *unavailable_context(void) { mark('N'); return NULL; }
                void unexpected_release(struct context *handle) { (void)handle; mark('!'); }
                int32_t use_context(const uint8_t *data, size_t size, struct context *handle, int32_t n) {
                    if (!handle || !size) return -1;
                    mark('0' + handle->ordinal);
                    return n < 0 ? -1 : data[0] + n + handle->ordinal * 100;
                }
            """)
            graph = root / "program.spg.json"
            e = GraphEdits()
            available = e.node("c_resource", c_tag="context", acquire="acquire_context",
                               acquire_params=["i32", "size"], release="release_context",
                               release_returns="size", archive=digest)
            unavailable = e.node("c_resource", c_tag="context", acquire="unavailable_context",
                                 release="unexpected_release", archive=digest)
            declaration = dict(kind="c_import", symbol="use_context",
                               signature={"params":["const_u8_bytes","i32"],"returns":"i32"},
                               borrow={"resource":available,"argument":1})
            operation = e.node(**declaration)
            data = e.node("parameter",name="data",ty="byte_view")
            number, = e.parameters(["number"])
            result = e.node("let",name="result",ty="i32",value=e.integer(0))
            outer = e.node("with_c_resource",resource=available,body=0,on_unavailable=0)
            inner = e.node("with_c_resource",resource=available,body=0,on_unavailable=0)
            failed = e.node("with_c_resource",resource=unavailable,body=0,on_unavailable=0)

            def step(owner):
                return e.node("unsafe_c_call", **{"import":operation, "args":[e.read(data), e.read(number)],
                                                "scope":owner})

            def add(value):
                return e.node("set", binding=result, value=e.binary("add", e.read(result), value))

            outer_step = step(outer)
            inner_body = e.node("block", statements=[add(step(outer)), add(step(inner))])
            outer_body = e.node("block", statements=[add(outer_step), inner])
            unavailable_adjustment = e.integer(10)
            failed_body = e.node("block", statements=[add(unavailable_adjustment)])
            for identifier, resource, body, on_unavailable in (
                (outer,available,outer_body,e.node("block",statements=[])),
                (inner,available,inner_body,e.node("block",statements=[])),
                (failed,unavailable,e.node("block",statements=[add(e.integer(1000))]),failed_body),
            ):
                node = dict(kind="with_c_resource",resource=resource,body=body,on_unavailable=on_unavailable)
                if resource == available:
                    node["args"] = [e.read(number), e.node("view_len", view=e.read(data))]
                e.requests.append(dict(op="replace",id=identifier,node=node))
            function = e.node("function",name="work",params=[data,number],returns="i32",result=e.read(result),
                              body=e.node("block",statements=[result,outer,failed]))
            e.node("module",name="api",functions=[function],exports=[function])
            for n, expected in ((7,446),(-7,7)):
                e.node("requirement",statement="Keep the result and release resources",
                       targets=[function],inputs=[[5],n],expected_result=expected,retained=True)
            e.commit(self.binary, graph)
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets), "MIZUME_TEST_TRACE":str(trace)}):
                reply, verified = call(self.binary, graph, "verify", {})
                self.assertFalse(reply["isError"], verified)
                self.assertTrue(all(row["passed"] for row in verified["function_checks"]), verified)
                self.assertEqual(trace.read_text(), "A1B12baN" * 2)
                reply, header = call(self.binary, graph, "build", dict(artifact="c_import_header",output="imports.h"))
                self.assertFalse(reply["isError"], header)
                text = (root / "imports.h").read_text()
                self.assertIn("struct context * acquire_context(int32_t, size_t);",text)
                self.assertIn("struct context * unavailable_context(void);",text)
                self.assertIn("size_t release_context(struct context *);",text)
                self.assertIn("int32_t use_context(const uint8_t *, size_t, struct context *, int32_t);",text)
                before = graph.read_bytes()
                state = json.loads(before)
                original = state["nodes"][str(outer_step)]
                resource = state["nodes"][str(available)]
                for edit, code in (
                    (dict(op="replace",id=outer_step,node=dict(original,scope=inner)), "invalid_c_resource_scope"),
                    (dict(op="replace",id=outer_step,node=dict(original,scope=failed)), "invalid_c_resource_scope"),
                    (dict(op="replace",id=operation,node=dict(declaration,archive=digest)), "invalid_c_resource_borrow"),
                    (dict(op="replace",id=operation,node=dict(declaration,borrow={"resource":available,"argument":3})),
                     "invalid_c_resource_borrow"),
                    (dict(op="replace",id=available,node=dict(resource,acquire_params=["i32"])), "arity_mismatch"),
                    (dict(op="replace",id=available,node=dict(resource,acquire_params=["size","i32"])), "type_mismatch"),
                    (dict(op="replace",id=available,node=dict(resource,acquire_params=["const_bytes","size"])),
                     "type_mismatch"),
                    (dict(op="replace",id=available,node=dict(resource,acquire_params=["mutable_bytes","size"])),
                     "invalid_c_resource"),
                ):
                    reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=[edit]))
                    self.assertTrue(reply["isError"], refused)
                    self.assertEqual(refused["diagnostics"][0]["code"], code)
                    self.assertEqual(graph.read_bytes(),before)
                next_id = state["next_id"]
                unavailable_block = state["nodes"][str(outer)]["on_unavailable"]
                edits = [
                    dict(op="insert",node=dict(kind="read",binding=data)),
                    dict(op="insert",node=dict(kind="read",binding=number)),
                    dict(op="insert",node=dict(kind="unsafe_c_call",scope=outer,args=[next_id,next_id+1],
                                               **{"import":operation})),
                    dict(op="insert",node=dict(kind="set",binding=result,value=next_id+2)),
                    dict(op="replace",id=unavailable_block,node=dict(kind="block",statements=[next_id+3])),
                ]
                reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=edits))
                self.assertTrue(reply["isError"], refused)
                self.assertEqual(refused["diagnostics"][0]["code"], "invalid_c_resource_scope")
                self.assertEqual(graph.read_bytes(),before)
                explicit = dict(declaration,borrow={"resource":available},layout={"arguments":[
                    {"part":"address","parameter":0},{"part":"length","parameter":0},
                    {"part":"resource"},{"part":"value","parameter":1},
                ]})
                edit = dict(op="replace",id=operation,node=explicit)
                reply, applied = call(self.binary,graph,"apply",dict(revision=1,edits=[edit],verify=True))
                self.assertFalse(reply["isError"],applied)
                self.assertEqual(len(applied["verified_requirements"]),2)
                self.assertEqual(trace.read_text(),"A1B12baN" * 4)

    def test_release_uses_its_staged_executable_for_old_criteria(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            trace = root / "trace"

            def library(label, offset):
                source = "#include <stdio.h>\n#include <stdlib.h>\n#include <stdint.h>\n"
                source += f"""int32_t step(int32_t value) {{
                    const char *path = getenv("MIZUME_TEST_TRACE");
                    if (path) {{
                        FILE *f = fopen(path, "a");
                        if (f == NULL) return 0;
                        fputc('{label}', f);
                        fclose(f);
                    }}
                    return value + {offset};
                }}"""
                return self.make_archive(root,assets,label,source)

            old, changed, compatible = library("A",1), library("B",2), library("C",1)
            graph = root / "program.spg.json"
            e = GraphEdits()
            imported = dict(kind="c_import",symbol="step",signature=dict(params=["i32"],returns="i32"),archive=old)
            binding = e.node(**imported)
            parameter, = e.parameters(["value"])
            result = e.node("unsafe_c_call", **{"import":binding,"args":[e.read(parameter)]})
            entry = e.function("run",[parameter],result)
            e.requests.append(dict(op="set_entry",entry=entry))
            original_example = dict(kind="requirement",statement="Exit 42",targets=[entry],inputs=[41],exit_code=42,retained=True)
            requirement = e.node(**original_example)
            e.commit(self.binary,graph)
            git(root,"init","--quiet")
            git(root,"add","--",graph.name)
            git(root,"commit","--quiet","-m","Approve the first archive")
            reference = git(root,"rev-parse","HEAD").stdout.strip()
            original = graph.read_bytes()
            compiles = root / "compiles"
            compiler = root / "clang"
            compiler.write_text('#!/bin/sh\necho build >> "$MIZUME_TEST_COMPILES"\nexec /usr/bin/clang "$@"\n')
            compiler.chmod(0o755)

            env = {"MIZUME_NATIVE_ARCHIVES":str(assets),"MIZUME_TEST_TRACE":str(trace),
                   "MIZUME_TEST_COMPILES":str(compiles),"PATH":str(root)+os.pathsep+os.environ["PATH"]}
            with patch.dict(os.environ,env):
                def deliver(archive, extra=()):
                    edit = dict(op="replace",id=binding,node=dict(imported,archive=archive))
                    return call(self.binary,graph,"deliver",dict(revision=1,output="program",preserve_from=reference,
                                    edits=[edit,*extra]))

                reply, failed = deliver(changed,[dict(op="set_requirement_retained",id=requirement,retained=False),
                    dict(op="replace",id=requirement,node=dict(original_example,exit_code=43))])
                self.assertTrue(reply["isError"],failed)
                self.assertEqual(failed["diagnostics"][0]["code"],"release_preservation_failed")
                self.assertEqual(trace.read_text(),"BAB")
                self.assertEqual(compiles.read_text().splitlines(),["build","build"])
                self.assertEqual(graph.read_bytes(),original)
                self.assertFalse((root/"program").exists())

                trace.write_text("")
                compiles.write_text("")
                reply, accepted = deliver(compatible)
                self.assertFalse(reply["isError"],accepted)
                self.assertEqual(accepted["artifact"]["status"],"published")
                self.assertEqual(accepted["preservation"]["checks"]["baseline_comparison"]["passes_in_both"],1)
                self.assertEqual(trace.read_text(),"CA")
                self.assertEqual(compiles.read_text().splitlines(),["build","build"])
                self.assertEqual(run([root/"program","41"],root,30)[0],42)
                self.assertEqual(trace.read_text(),"CAC")

    def test_library_delivery_publishes_the_library_that_c_examples_loaded(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            trace = root / "library-inode"
            archive = self.make_archive(root,assets,"identity",r"""
#define _GNU_SOURCE
#define _DARWIN_C_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
int32_t library_identity(int32_t value, uint8_t *output, size_t capacity) {
    Dl_info info;
    struct stat file;
    const char *trace = getenv("MIZUME_TEST_LIBRARY_INODE");
    if (capacity != 2 || !trace || !dladdr((void *)&library_identity, &info) || stat(info.dli_fname, &file)) return 0;
    FILE *out = fopen(trace, "a");
    if (!out) return 0;
    fprintf(out, "%llu\n", (unsigned long long)file.st_ino);
    fclose(out);
    output[0] = (uint8_t)value;
    return 2;
}
""")
            graph = root / "library.spg.json"
            e = GraphEdits()
            signature = dict(params=["i32", "mutable_bytes"], returns="i32")
            binding = e.node("c_import", symbol="library_identity", signature=signature, archive=archive)
            parameter, = e.parameters(["value"])
            output_parameter = e.node("parameter", name="output", ty="byte_output")
            argument, offset = e.read(parameter), e.integer(0)
            expression = e.binary("add", argument, offset)
            body = e.node("unsafe_c_call", **{"import": binding, "args": [expression, e.read(output_parameter)]})
            function = e.function("identity", [parameter, output_parameter], body)
            e.node("module",name="api",functions=[function],exports=[function])
            boundary = e.node("c_export",symbol="identity",function=function,signature=signature)
            e.commit(self.binary,graph)
            original = graph.read_bytes()
            target = root / library_name("libidentity")
            args = dict(revision=1,artifact="dylib",output=target.name)
            acceptance = dict(kind="requirement",statement="Native C identity",targets=[boundary],
                              inputs=[42, {"output": {"initial": [0, 0], "expected": [42, 0]}}],
                              expected_result=2, retained=True)

            env = {"MIZUME_NATIVE_ARCHIVES":str(assets),"MIZUME_TEST_LIBRARY_INODE":str(trace)}
            with patch.dict(os.environ,env):
                change = dict(op="insert",node=dict(acceptance,targets=[function]))
                reply, missing = call(self.binary,graph,"deliver",dict(args,edits=[change]))
                self.assertTrue(reply["isError"],missing)
                self.assertEqual(missing["diagnostics"][0]["code"],"no_c_boundary_requirements")
                self.assertFalse(target.exists())
                self.assertEqual(graph.read_bytes(),original)

                change = dict(op="insert",node=acceptance)
                reply, receipt = call(self.binary,graph,"deliver",dict(args,edits=[change]))
                self.assertFalse(reply["isError"],receipt)
                self.assertEqual(receipt["artifact"]["status"],"published")
                self.assertEqual(target.stat().st_ino,int(trace.read_text()))
                self.assertEqual(installed_names(target), [loader_name(target.name)])

                git(root, "init", "--quiet")
                git(root, "add", "--", graph.name)
                git(root, "commit", "--quiet", "-m", "Approve the original C output")
                reference = git(root, "rev-parse", "HEAD").stdout.strip()
                requirement = receipt["verified_requirements"][0]
                original = graph.read_bytes()
                args = dict(args, revision=2, preserve_from=reference, output=library_name("next"))
                altered = dict(acceptance, inputs=[42, {"output": {"initial": [0, 0], "expected": [43, 0]}}])
                edits = [dict(op="replace", id=offset, node=dict(kind="i32", value=1)),
                         dict(op="set_requirement_retained", id=requirement, retained=False),
                         dict(op="replace", id=requirement, node=altered)]
                trace.write_text("")
                reply, refused = call(self.binary, graph, "deliver", dict(args, edits=edits))
                self.assertTrue(reply["isError"], refused)
                diagnostic = refused["diagnostics"][0]
                self.assertEqual(diagnostic["code"], "release_preservation_failed")
                self.assertEqual(diagnostic["release_preservation"]["checks"]["baseline_comparison"]["regression"], 1)
                fresh, baseline, old_candidate = trace.read_text().splitlines()
                self.assertEqual(fresh, old_candidate)
                self.assertNotEqual(fresh, baseline)
                self.assertFalse((root / args["output"]).exists())
                self.assertEqual(graph.read_bytes(), original)

                trace.write_text("")
                change = dict(op="replace", id=expression,
                              node=dict(kind="binary", op="subtract", left=argument, right=offset))
                reply, accepted = call(self.binary, graph, "deliver", dict(args, edits=[change]))
                self.assertFalse(reply["isError"], accepted)
                self.assertEqual(accepted["preservation"]["checks"]["baseline_comparison"]["passes_in_both"], 1)
                self.assertEqual(accepted["artifact"]["status"], "published")
                fresh, baseline = map(int, trace.read_text().splitlines())
                self.assertEqual((root / args["output"]).stat().st_ino, fresh)
                self.assertNotEqual(fresh, baseline)

    def test_output_expectations_share_one_call_to_the_same_public_input(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()
            trace = root / "calls"
            archive = self.make_archive(root, assets, "write", r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
int32_t write_result(uint8_t *output, size_t capacity) {
    const char *path = getenv("MIZUME_TEST_CALLS");
    FILE *calls = path ? fopen(path, "a+") : NULL;
    if (!calls || capacity != 2) return -1;
    if (fseek(calls, 0, SEEK_END)) { fclose(calls); return -2; }
    output[1] = ftell(calls) < 2 ? 65 : 66;
    fputc('x', calls);
    fclose(calls);
    return 2;
}
""")
            graph = root / "library.spg.json"
            e = GraphEdits()
            signature = dict(params=["mutable_bytes"], returns="i32")
            binding = e.node("c_import", symbol="write_result", signature=signature, archive=archive)
            parameter = e.node("parameter", name="output", ty="byte_output")
            body = e.node("unsafe_c_call", **{"import": binding, "args": [e.read(parameter)]})
            function = e.function("fill", [parameter], body)
            e.node("module", name="api", functions=[function], exports=[function])
            boundary = e.node("c_export", symbol="fill", function=function, signature=signature)
            for index, want in enumerate(([9, 65], [9, 66], None)):
                output = {"initial": [9, 8]}
                if want is not None:
                    output["expected"] = want
                e.node("requirement", statement=f"Observation {index}", targets=[boundary],
                       inputs=[{"output": output}], expected_result=2, retained=True)
            e.commit(self.binary, graph)
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets), "MIZUME_TEST_CALLS": str(trace)}):
                reply, report = call(self.binary, graph, "verify", {})
                self.assertFalse(reply["isError"], report)
                checks = report["function_checks"]
                self.assertEqual([row["passed"] for row in checks], [True, False, True])
                self.assertEqual(trace.read_text(), "x")
                self.assertEqual(checks[1]["outputs"][0]["first_difference"], {"index": 1, "expected": 66, "actual": 65})
                self.assertNotIn("outputs", checks[2])

                trace.write_text("")
                before = graph.read_bytes()
                new_note = dict(op="insert", node=dict(kind="requirement", statement="Release note", targets=[boundary]))
                reply, refusal = call(self.binary, graph, "deliver", dict(revision=1, artifact="dylib",
                                      output=library_name("refused"), edits=[new_note]))
                self.assertTrue(reply["isError"], refusal)
                self.assertEqual(refusal["diagnostics"][0]["node"], checks[1]["requirement"])
                self.assertEqual(trace.read_text(), "x")
                self.assertEqual(graph.read_bytes(), before)
                self.assertFalse((root / library_name("refused")).exists())

    def test_derives_retained_pipeline_examples_from_the_approved_c_entry(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            records = library_name("records")
            wrong_output = library_name("wrong")
            assets = root / "archives"
            assets.mkdir()
            digest = self.make_archive(root, assets, "step", """
                #include <stddef.h>
                #include <stdint.h>
                static uint32_t calls;
                uint32_t provided(uint32_t seed, const uint8_t *bytes, size_t n) {
                    seed *= 3;
                    for (size_t index = 0; index < n; ++index) seed += bytes[index];
                    return seed + ++calls;
                }
            """)
            graph = root / "program.spg.json"
            e = GraphEdits()
            signature = dict(params=["u32","const_u8_bytes"], returns="u32")
            imported = e.node("c_import", symbol="provided", signature=signature, archive=digest)
            seed, = e.parameters(["seed"])
            data = e.node("parameter", name="data", ty="byte_view")
            expr = e.node("unsafe_c_call", **{"import":imported, "args":[e.read(seed), e.read(data)]})
            function = e.function("accumulate", [seed,data], expr)
            e.node("module", name="api", functions=[function], exports=[function])
            entry = e.node("c_export", symbol="accumulate", function=function, signature=signature)
            example = dict(kind="requirement", statement="Keep the original C result", targets=[entry],
                           inputs=[5,[2,7]], expected_result=24, retained=True)
            example_id = e.node(**example)
            e.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Incorrect stored result")
            bad = git(root, "rev-parse", "HEAD").stdout.strip()

            edited = dict(example, expected_result=25)
            reply, fixed = call(self.binary, graph, "apply", dict(revision=1, edits=[
                dict(op="set_requirement_retained", id=example_id, retained=False),
                dict(op="replace", id=example_id, node=edited),
            ]))
            self.assertFalse(reply["isError"], fixed)
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Approved C entry results")
            approved = git(root, "rev-parse", "HEAD").stdout.strip()
            before = graph.read_bytes()
            symbols = {"both":None, "reversed":[1,0], "second":[1], "seed_only":[]}
            header = root / "pipelines.h"
            header.write_text("#include <stddef.h>\n#include <stdint.h>\n" + "".join(
                f"uint32_t {symbol}(uint32_t, const uint8_t *, size_t, const uint8_t *, size_t);\n"
                for symbol in symbols
            ))
            requested = [dict(symbol=name, **({} if order is None else dict(views=order)))
                         for name, order in symbols.items()]
            recipe = dict(op="export_c_byte_pipelines", header=header.name, accumulator=function,
                          pipelines=requested, example_source=dict(commit=bad, entry=entry))
            args = dict(revision=2, artifact="dylib", output=records, edits=[recipe])
            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
                reply, failure = call(self.binary, graph, "deliver", args)
                self.assertTrue(reply["isError"], failure)
                self.assertEqual(failure["diagnostics"][0]["code"], "reference_observation_mismatch")
                self.assertEqual(graph.read_bytes(), before)
                self.assertFalse((root / records).exists())

                query = dict(header=header.name, symbols=list(symbols),
                             release=dict(output=records, preserve_from="HEAD"))
                reply, inspected = call(self.binary, graph, "inspect_c_header", query)
                self.assertFalse(reply["isError"], inspected)
                planned = inspected["byte_pipeline"]["candidate_call"]
                self.assertEqual(planned["tool"], "deliver")
                self.assertEqual(planned["arguments"]["revision"], 2)
                self.assertEqual(planned["arguments"]["preserve_from"], approved)
                self.assertEqual(planned["arguments"]["edits"][0]["example_source"],
                                 dict(commit=approved, entry=entry))
                self.assertEqual(graph.read_bytes(), before)
                self.assertFalse((root / records).exists())
                query["release"]["example_entry"] = entry + 1
                reply, wrong_entry = call(self.binary, graph, "inspect_c_header", query)
                self.assertFalse(reply["isError"], wrong_entry)
                self.assertNotIn("candidate_call", wrong_entry["byte_pipeline"])
                self.assertEqual(wrong_entry["byte_pipeline"]["release"]["example_entries"], [entry])

                planned["arguments"]["receipt"] = "full"
                planned["arguments"]["diagnostics"] = "full"
                planned["arguments"]["edits"][0].update(pipelines=requested, retained=False)
                reply, release = call(self.binary, graph, planned["tool"], planned["arguments"])
                self.assertFalse(reply["isError"], release)
                self.assertEqual(release["artifact"]["status"], "published")
                declared = release["refactorings"][0]["declared_exports"]
                nodes = json.loads(graph.read_bytes())["nodes"]
                for export, expected in zip(declared, [63,73,23,5], strict=True):
                    proof, = export["examples"]
                    case = nodes[str(proof)]
                    self.assertEqual(case["targets"], [export["id"]])
                    self.assertEqual(case["inputs"], [5,[2],[7]])
                    self.assertEqual(case["expected_result"], expected)
                    self.assertTrue(case["retained"])
                    self.assertIn(approved, case["statement"])
                    self.assertIn(proof, release["verified_requirements"])

                both = nodes[str(declared[0]["function"])]
                outer = nodes[str(both["result"])]
                inner = nodes[str(outer["args"][0])]
                header_read, payload_read = inner["args"][1], outer["args"][1]
                wrong = [dict(op="replace", id=header_read, node=nodes[str(payload_read)]),
                         dict(op="replace", id=payload_read, node=nodes[str(header_read)])]
                published = graph.read_bytes()
                reply, failure = call(self.binary, graph, "deliver", dict(
                    revision=release["revision"], artifact="dylib", output=wrong_output, edits=wrong))
                self.assertTrue(reply["isError"], failure)
                mismatch, = failure["diagnostics"]
                self.assertEqual(mismatch["code"], "function_example_failed")
                self.assertEqual(mismatch["node"], declared[0]["examples"][0])
                self.assertEqual(mismatch["function_result"]["actual"], 73)
                self.assertEqual(graph.read_bytes(), published)
                self.assertFalse((root / wrong_output).exists())
