"""Exercise independently advancing borrowed rows and the released comparison CLI."""
import json
from itertools import zip_longest
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, ROOT, call, regression_binary

COMPONENT = ROOT / "apps/line-compare/compare.component.json"
IO = ROOT / "stdlib/io.spg.json"


def observe(left, right):
    def frames(data):
        parts = data.split(b"\n")
        yield from ((row, True) for row in parts[:-1])
        if parts[-1]:
            yield parts[-1], False

    counts = dict(matched=0, changed=0, left_only=0, right_only=0, first_difference=None)
    for count, (a, b) in enumerate(zip_longest(frames(left), frames(right)), 1):
        key = ("matched" if a == b else "right_only" if a is None else
               "left_only" if b is None else "changed")
        counts[key] += 1
        if key != "matched" and counts["first_difference"] is None:
            counts["first_difference"] = count
    return int(counts["first_difference"] is not None), counts


class LineCompareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name).resolve()
        cls.compiler = regression_binary()
        for source in (COMPONENT, IO):
            copyfile(source, cls.root / source.name)
        cls.executable = cls.root / "line-compare"
        reply, evidence = call(cls.compiler, cls.root / "compare.spg.json", "deliver", dict(
            revision=0, output=cls.executable.name,
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(evidence)
        cls.saved_checks = len(evidence["verified_requirements"])

    def test_observes_both_files_across_disagreeing_windows(self):
        self.assertEqual(self.saved_checks, 16)
        rng = Random(96)
        prefix = b"\0" * 32_767 + b"\n"
        suffix = b"last\0row"
        middle = [bytes(rng.choice(b"abc\r\0\xff") for _ in range(rng.randrange(100))) for _ in range(3000)]
        shared = b"\n".join(middle)
        different = b"\n".join(middle[:300] + [b"x" * 80_007] + middle[301:])
        left, right = self.root / "left.bin", self.root / "right.bin"
        cases = [
            (prefix + shared + b"\n" + suffix, prefix + shared + b"\n" + suffix),
            (prefix + shared + b"\n" + suffix, prefix + different + b"\n" + suffix + b"\n"),
            (b"", b"\n" * 80_000), (shared, shared + b"\n\n"),
        ]
        for a, b in cases:
            left.write_bytes(a)
            right.write_bytes(b)
            expected_status, report = observe(a, b)
            result = run([self.executable, left, right], capture_output=True, timeout=12)
            self.assertEqual((result.returncode, result.stderr), (expected_status, b""))
            self.assertEqual(json.loads(result.stdout), report)
            self.assertEqual(left.read_bytes(), a)
            self.assertEqual(right.read_bytes(), b)

    def test_standard_input_behaves_like_an_independent_file_on_either_side(self):
        path = self.root / "stdin-peer"
        file_bytes = b"header\n" + b"\0" * 80_301 + b"\nfooter"
        pipeline = file_bytes + b"\nlast\n"
        path.write_bytes(file_bytes)
        for args, a, b in ((["-", path], pipeline, file_bytes), ([path, "-"], file_bytes, pipeline)):
            expected_status, report = observe(a, b)
            result = run([self.executable, *args], input=pipeline, capture_output=True, timeout=12)
            self.assertEqual((result.returncode, result.stderr), (expected_status, b""))
            self.assertEqual(json.loads(result.stdout), report)
        reply, overview = call(self.compiler, self.root / "compare.spg.json", "overview",
                               dict(names=["line_compare"], include_file_effects=True))
        self.assertFalse(reply["isError"], overview)
        self.assertIn("stream_read", overview["roots"][0]["file_effects"])

    def test_standard_input_cap_is_local_and_double_dash_consumes_no_bytes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            component = json.loads(COMPONENT.read_bytes())
            fold, = [node for node in component["nodes"].values() if node["kind"] == "fold_line_pair"]
            for limits in (fold["left"], fold["right"]):
                limits["stdin_max_bytes"] = 4
            (root / "small.component.json").write_text(json.dumps(component))
            copyfile(IO, root / IO.name)
            executable = root / "small"
            reply, result = call(self.compiler, root / "small.spg.json", "deliver", dict(
                revision=0, output=executable.name,
                edits=[dict(op="assemble_component", component="small.component.json")]))
            self.assertFalse(reply["isError"], result)
            peer = root / "-"
            peer.write_bytes(b"a\nb\nc\n")
            for args in (["-", "./-"], ["./-", "-"]):
                good = run([executable, *args], input=b"a\nb\n", cwd=root, capture_output=True, timeout=12)
                self.assertEqual((good.returncode, good.stderr), (1, b""))
                bad = run([executable, *args], input=b"a\nb\nc", cwd=root, capture_output=True, timeout=12)
                self.assertEqual((bad.returncode, bad.stdout, bad.stderr),
                                 (65, b"", b'{"error":"limit_reached"}\n'))
            with peer.open("rb") as stdin:
                refused = run([executable, "-", "-"], stdin=stdin, capture_output=True, timeout=12)
                self.assertEqual((refused.returncode, refused.stdout), (74, b""))
                self.assertEqual(stdin.tell(), 0)
            self.assertEqual(peer.read_bytes(), b"a\nb\nc\n")

    def test_declaring_only_the_left_read_does_not_cover_the_right_path(self):
        source = json.loads(COMPONENT.read_bytes())
        policy, = [node for node in source["nodes"].values() if "allowed_file_effects" in node]
        policy["allowed_file_effects"].pop()
        component = self.root / "left-only.component.json"
        component.write_text(json.dumps(source))
        graph = self.root / "left-only.spg.json"
        reply, result = call(self.compiler, graph, "apply", dict(revision=0,
                            edits=[dict(op="assemble_component", component=component.name)]))
        self.assertTrue(reply["isError"], result)
        self.assertIn("file_path_not_allowed", {issue["code"] for issue in result["diagnostics"]})
        self.assertFalse(graph.exists())

    def test_advances_from_the_updated_state_and_obeys_a_shared_read_limit(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "cursor.spg.json"
            e = GraphEdits()
            left_path, right_path = [e.node("parameter", name=side, ty="path") for side in ("left", "right")]
            state = e.node("parameter", name="state", ty="i32")
            status = e.node("let", name="status", ty="i32", value=e.integer(0))
            bound = e.integer(1)
            current = e.read(state)
            next_left = e.binary("less_than", bound, current)

            def stream(path, advance=None):
                stream = dict(path=e.read(path), binding=e.node("parameter", name="line", ty="byte_view"),
                              present=e.node("parameter", name="present", ty="bool"))
                if advance is not None:
                    stream["advance"] = advance
                return stream

            fold = e.node("fold_line_pair", left=stream(left_path, next_left), right=stream(right_path),
                          initial=e.integer(0), state=state, update=e.binary("add", e.read(state), e.integer(1)),
                          max_buffer_bytes=2, max_line_bytes=32, status=status)
            steps = e.node("let", name="steps", ty="i32", value=fold)
            entry = e.node("function", name="steps", params=[left_path, right_path], returns="i32",
                           body=e.node("block", statements=[status, steps]),
                           result=e.binary("add", e.read(steps), e.read(status)))
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("requirement", statement="Both paths share an eight-byte limit", targets=[entry], retained=True,
                   file_read_limits=[dict(max_bytes=8, scope="per_invocation")])
            for files, exit_code in ((dict(left="a\nb\n", right="q\nr\n"), 3),
                                     (dict(left="a\nb\n", right="q\nr\ns\n"), 65)):
                e.node("requirement", statement="Advance with the new state or discard it on limit failure",
                       targets=[entry], retained=True, inputs=["left", "right"], exit_code=exit_code,
                       files=dict(setup=files, expect=files))
            e.commit(self.compiler, graph)
            reply, evidence = call(self.compiler, graph, "verify", {})
            self.assertFalse(reply["isError"], evidence)
            self.assertTrue(all(case["passed"] for case in evidence["checks"]), evidence)
            before = graph.read_bytes()
            edits = [dict(op="replace", id=next_left, node=dict(kind="bool", value=False)),
                     *(dict(op="remove", id=node) for node in (bound, current))]
            reply, rejected = call(self.compiler, graph, "apply", dict(revision=1, edits=edits, verify=True))
            self.assertTrue(reply["isError"], rejected)
            actual_codes = [issue["acceptance"]["actual"]["code"] for issue in rejected["diagnostics"]
                            if issue.get("acceptance")]
            self.assertIn(65, actual_codes)
            self.assertEqual(graph.read_bytes(), before)
