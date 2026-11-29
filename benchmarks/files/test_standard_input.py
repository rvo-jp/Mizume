"""Exercise the standard input capability and distinct saved input observations."""
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, observe_stop_before_eof, regression_binary


class StandardInputTests(unittest.TestCase):
    binary = regression_binary()

    def test_enforces_a_separate_budget_and_groups_cases_only_by_exact_stdin(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "stream.spg.json"
            e = GraphEdits()
            path = e.node("parameter", name="source", ty="path")
            status = e.node("let", name="status", ty="i32", value=e.integer(0))
            state, octet = e.parameters(["state", "byte"])
            fold = e.node("fold_file", path=e.read(path), initial=e.integer(0), state=state, byte=octet,
                          update=e.binary("add", e.read(state), e.integer(1)), status=status,
                          max_buffer_bytes=2, stdin_max_bytes=3)
            consumed = e.node("let", name="consumed", ty="i32", value=fold)
            entry = e.node("function", name="count_input", params=[path], returns="i32",
                           body=e.node("block", statements=[status, consumed]),
                           result=e.binary("add", e.read(consumed), e.read(status)))
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("command_line", entry=entry, help="Usage: count-input SOURCE\n")
            e.node("requirement", statement="Ordinary files can have a different limit", targets=[entry],
                   retained=True, file_read_limits=[dict(parameter=path, max_bytes=6)])

            def condition(data, result):
                return dict(kind="requirement", statement="Verify the named standard-input case", targets=[entry],
                            retained=True, argv=["-"], exit_code=result, streams=dict(stdin=data))

            first = e.node(**condition("aaa", 3))
            e.node(**condition(dict(byte=97, count=3), 3))
            oversized = e.node(**condition("abcd", 65))
            e.node(**condition("", 0))
            e.commit(self.binary, graph)
            reply, evidence = call(self.binary, graph, "verify", {})
            self.assertFalse(reply["isError"], evidence)
            self.assertEqual(len(evidence["runs"]), 3)
            self.assertEqual([sample["stdin_bytes"] for sample in evidence["runs"]], [3, 4, 0])
            checked = {row["requirement"]: row for row in evidence["checks"]}
            self.assertNotEqual(checked[first]["run"], checked[oversized]["run"])
            reply, metadata = call(self.binary, graph, "nodes", dict(ids=[first], file_sizes_only=True))
            self.assertFalse(reply["isError"], metadata)
            saved = metadata["nodes"][0]["node"]
            self.assertEqual(saved["stream_sizes"], dict(stdin=3))
            self.assertNotIn("streams", saved)
            reply, overview = call(self.binary, graph, "overview", dict(names=["count_input"],
                                                                          include_file_effects=True))
            self.assertFalse(reply["isError"], overview)
            self.assertEqual(overview["roots"][0]["file_effects"]["stream_read"]["operation"], fold)

            reply, artifact = call(self.binary, graph, "build", dict(output="count-input"))
            self.assertFalse(reply["isError"], artifact)
            (root / "-").write_bytes(b"abcde")
            for name, data, code in (("-", b"abcd", 65), ("-", b"abc", 3), ("./-", b"abcd", 5)):
                result = run([root / "count-input", name], input=data, cwd=root, capture_output=True, timeout=10)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (code, b"", b""))

            baseline = graph.read_bytes()
            reply, refused = call(self.binary, graph, "apply", dict(revision=1, verify=True, edits=[
                dict(op="insert", node=condition("ab", 3))]))
            self.assertTrue(reply["isError"], refused)
            self.assertEqual(refused["diagnostics"][0]["acceptance"]["actual"]["code"], 2)
            self.assertEqual(graph.read_bytes(), baseline)

    def test_byte_fold_processes_the_last_allowed_byte_before_probing(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "bytes.spg.json"
            e = GraphEdits()
            path = e.node("parameter", name="source", ty="path")
            state, byte = e.parameters(["state", "byte"])
            count = e.binary("add", e.read(state), e.integer(1))
            stop = e.binary("equal", e.read(state), e.integer(5))
            fold = e.node("fold_file", path=e.read(path), initial=e.integer(0), state=state,
                          byte=byte, update=count, until=stop, max_buffer_bytes=3, stdin_max_bytes=5)
            entry = e.function("first_five_bytes", [path], fold)
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("command_line", entry=entry, help="Usage: first-five-bytes SOURCE\n")
            e.commit(self.binary, graph)
            reply, artifact = call(self.binary, graph, "build", dict(output="first-five-bytes"))
            self.assertFalse(reply["isError"], artifact)

            command = [root / "first-five-bytes", "-"]
            for data in (b"12345", b"1234567"):
                with self.subTest(data=data):
                    observed = observe_stop_before_eof(command, data)
                    self.assertEqual((observed.returncode, observed.stdout, observed.stderr), (5, b"", b""))

    def test_line_limits_preserve_a_completed_stop_and_reject_an_unfinished_row(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "rows.spg.json"
            e = GraphEdits()
            path = e.node("parameter", name="source", ty="path")
            state, = e.parameters(["state"])
            line = e.node("parameter", name="line", ty="byte_view")
            update = e.binary("add", e.read(state), e.integer(1))
            stop = e.binary("equal", e.read(state), e.integer(2))
            fold = e.node("fold_file", path=e.read(path), initial=e.integer(0), state=state,
                          line=dict(binding=line, max_bytes=8), update=update, until=stop,
                          max_buffer_bytes=3, stdin_max_bytes=5)
            entry = e.function("first_two_lines", [path], fold)
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("command_line", entry=entry, help="Usage: first-two-lines SOURCE\n")
            e.commit(self.binary, graph)
            reply, artifact = call(self.binary, graph, "build", dict(output="first-two-lines"))
            self.assertFalse(reply["isError"], artifact)

            for data, code in ((b"x\nab\nmore", 2), (b"x\nabc", 2), (b"x\nabc\n", 65), (b"x\n", 1), (b"", 0)):
                with self.subTest(data=data):
                    observed = run([root / "first-two-lines", "-"], input=data, cwd=root,
                                   capture_output=True, timeout=5)
                    self.assertEqual((observed.returncode, observed.stdout, observed.stderr),
                                     (code, b"", b""))
