"""A scoped relative read keeps its path origin, failure state, and byte budget."""

import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class DirectoryInputTests(unittest.TestCase):
    def test_scoped_input_contract_and_budget(self):
        binary = regression_binary()
        with TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            graph = work / "candidate.spg.json"
            local = work / "approved"
            local.mkdir()
            (local / "one").write_bytes(b"abc")
            other = work / "other"
            other.mkdir()
            (other / "one").write_bytes(b"xyz")
            e = GraphEdits()
            root = e.node("parameter", name="root", ty="path")
            alternate = e.node("parameter", name="alternate", ty="path")
            name = e.node("parameter", name="leaf", ty="byte_view")
            status = e.node("let", name="status", ty="i32", value=e.integer(0))
            path = e.read(root)
            fallback = e.node("set", binding=status, value=e.integer(74))
            unavailable = e.node("block", statements=[fallback])
            directory = e.node("with_directory_input", path=path, body=0, on_unavailable=unavailable)

            reads = []
            for _ in range(2):
                requested = {"directory": directory, "name": e.read(name),
                             "length": e.node("size", value=3), "status": status}
                value = e.node("byte_buffer", name="contents", relative=requested)
                output = e.node("write_stream", buffer=value, stream="stdout")
                reads.extend([value, output])
            body = e.node("block", statements=reads)
            e.requests[directory]["node"]["body"] = body
            entry = e.node("function", name="read_scoped_leaf", params=[root, alternate, name],
                           returns="i32", body=e.node("block", statements=[status, directory]),
                           result=e.read(status))
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("command_line", entry=entry, help="Usage: sample ROOT ALTERNATE NAME\n")
            e.node("requirement", statement="Only relative opens anchored at the approved argument",
                   targets=[entry], retained=True,
                   allowed_file_effects=[{"effect": "read_relative", "parameter": root}])
            e.node("requirement", statement="Each exact read reserves its EOF check",
                   targets=[entry], retained=True,
                   file_read_limits=[{"parameter": root, "scope": "per_invocation", "max_bytes": 7}])
            attached, committed = call(binary, graph, "apply", dict(revision=0, edits=e.requests[1:]))
            self.assertFalse(attached["isError"], committed)

            information, observed = call(binary, graph, "overview", dict(
                names=["read_scoped_leaf"], include_file_paths=True,
            ))
            self.assertFalse(information["isError"], observed)
            [reported] = observed["roots"]
            self.assertEqual(reported["file_effects"]["read_relative"]["operation"], directory)
            self.assertNotIn("read", reported["file_effects"])
            self.assertIn("read_relative", reported["file_paths"])

            built, result = call(binary, graph, "build", {"output": "test-program"})
            self.assertFalse(built["isError"], result)
            for filename, condition in (("one", (65, b"abc")), ("../other/one", (65, b"")), ("missing", (65, b""))):
                with self.subTest(filename=filename):
                    completed = subprocess.run([work / "test-program", local, other, filename],
                                               capture_output=True, timeout=5)
                    self.assertEqual((completed.returncode, completed.stdout), condition)
                    self.assertEqual(completed.stderr, b"")

            before = graph.read_bytes()
            snapshot = json.loads(before)
            nodes = snapshot["nodes"]
            first = nodes[str(reads[0])]
            relative = first["relative"]
            edited = [
                ("file_path_not_allowed", [
                    dict(op="replace", id=path, node=dict(kind="read", binding=alternate)),
                ]),
                ("file_effect_not_allowed", [
                    dict(op="replace", id=reads[0], node=dict(kind="byte_buffer", name="contents",
                                                            source=relative["name"])),
                    dict(op="replace", id=relative["name"], node=dict(kind="read", binding=root)),
                    dict(op="remove", id=relative["length"]),
                ]),
                ("binding_out_of_scope", [
                    dict(op="replace", id=directory, node=dict(
                        kind="with_directory_input", path=path, body=unavailable, on_unavailable=body)),
                ]),
                ("invalid_relative_read_status", [
                    dict(op="replace", id=reads[0], node={
                        **first, "relative": {**relative, "status": alternate},
                    }),
                ]),
            ]
            edited.append(("invalid_executable_argv", [
                dict(op="insert", node=dict(
                    kind="requirement", statement="A fixture cannot name its parent",
                    targets=[entry], argv=["..", "other", "one"], exit_code=65,
                    streams={"stdout": "", "stderr": ""},
                )),
            ]))
            for expected, edits in edited:
                with self.subTest(expected=expected):
                    reply, value = call(binary, graph, "apply", dict(revision=snapshot["revision"], edits=edits))
                    self.assertTrue(reply["isError"], value)
                    self.assertIn(expected, [diagnostic["code"] for diagnostic in value["diagnostics"]])
                    self.assertEqual(graph.read_bytes(), before)

    def test_relative_file_scope_preserves_a_nested_failure(self):
        compiler = regression_binary()
        with TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            root_dir = work / "inputs"
            root_dir.mkdir()
            (root_dir / "outer").write_bytes(b"a")
            graph = work / "relative-ranges.spg.json"
            e = GraphEdits()
            root = e.node("parameter", name="root", ty="path")
            status = e.node("let", name="status", ty="i32", value=e.integer(0))
            fallback = e.node("set", binding=status, value=e.integer(74))
            unavailable = e.node("block", statements=[fallback])
            rooted = e.node("with_directory_input", path=e.read(root), body=0, on_unavailable=unavailable)
            outer_size = e.node("parameter", name="outer_size", ty="size")
            inner_size = e.node("parameter", name="inner_size", ty="size")

            def relative(name):
                return dict(directory=rooted,
                            name=e.node("byte_view_literal", bytes=list(name)),
                            length=e.node("size", value=1),
                            status=status)

            inner_spec = relative(b"missing")
            inner = e.node("with_file_input", relative=inner_spec, extent=inner_size,
                           body=e.node("block", statements=[]))
            outer = e.node("with_file_input", relative=relative(b"outer"), extent=outer_size,
                           body=e.node("block", statements=[inner]))
            scope = e.node("block", statements=[outer])
            e.requests[rooted]["node"]["body"] = scope
            top = e.node("block", statements=[status, rooted])
            entry = e.node("function", name="check_nested_file", params=[root], returns="i32",
                           body=top, result=e.read(status))
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("requirement", statement="Open only files under the argument",
                   targets=[entry], retained=True,
                   allowed_file_effects=[dict(effect="read_relative", parameter=root)])
            e.commit(compiler, graph)

            launched, build = call(compiler, graph, "build", {"output": "relative-ranges"})
            self.assertFalse(launched["isError"], build)
            completed = subprocess.run([work / "relative-ranges", root_dir], capture_output=True, timeout=5)
            self.assertEqual((completed.returncode, completed.stdout, completed.stderr), (65, b"", b""))
            (root_dir / "missing").write_bytes(b"b")
            completed = subprocess.run([work / "relative-ranges", root_dir], capture_output=True, timeout=5)
            self.assertEqual((completed.returncode, completed.stdout, completed.stderr), (0, b"", b""))

            good = graph.read_bytes()
            snapshot = json.loads(good)
            for edits, expected in (
                ([dict(op="insert", node=dict(kind="read", binding=root)),
                  dict(op="replace", id=inner, node={
                      **snapshot["nodes"][str(inner)], "path": snapshot["next_id"],
                  })], "conflicting_file_inputs"),
                ([dict(op="replace", id=scope, node=dict(kind="block", statements=[])),
                  dict(op="replace", id=top, node=dict(kind="block", statements=[status, rooted, outer]))],
                 "binding_out_of_scope"),
            ):
                with self.subTest(expected=expected):
                    reply, result = call(compiler, graph, "apply", dict(revision=snapshot["revision"], edits=edits))
                    self.assertTrue(reply["isError"], result)
                    self.assertIn(expected, [diagnostic["code"] for diagnostic in result["diagnostics"]])
                    self.assertEqual(graph.read_bytes(), good)
