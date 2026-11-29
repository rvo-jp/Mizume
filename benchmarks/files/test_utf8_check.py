"""Exercise the shipped scanner through its native executable and public module."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, ROOT, call, observe_stop_before_eof, regression_binary

COMPONENT = ROOT / "apps/utf8-check/checker.component.json"
LIBRARY = ROOT / "stdlib/text.spg.json"
FILE_STATUS = ROOT / "stdlib/io.spg.json"


class Utf8CheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compiler = regression_binary()
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name).resolve()
        for source in (COMPONENT, LIBRARY, FILE_STATUS):
            copyfile(source, cls.root / source.name)
        cls.graph = cls.root / "validator.spg.json"
        envelope, evidence = call(cls.compiler, cls.graph, "deliver", dict(
            revision=0, edits=[dict(op="assemble_component", component=COMPONENT.name)],
            output="utf8-check"))
        if envelope["isError"]:
            raise ValueError(evidence)
        cls.executable = cls.root / "utf8-check"
        cls.verified = evidence["verified_requirements"]

    def test_only_imports_the_selected_library_and_publishes_with_saved_output(self):
        nodes = json.loads(self.graph.read_bytes())["nodes"].values()
        self.assertEqual({node["name"] for node in nodes if node["kind"] == "module"},
                         {"utf8", "file_status"})
        self.assertEqual(len(self.verified), 13)

    def test_reports_an_invalid_byte_while_standard_input_stays_open(self):
        observed = observe_stop_before_eof([self.executable, "-"], b"A\xf0\x9f0")
        self.assertEqual((observed.returncode, observed.stdout), (65, b""))
        self.assertEqual(json.loads(observed.stderr), dict(scalars=1, error="invalid_utf8", byte=3))

    def check_report(self, data, name="input", after_terminator=False):
        try:
            scalars = len(data.decode("utf-8"))
            error = byte = None
        except UnicodeDecodeError as failure:
            scalars = len(data[:failure.start].decode("utf-8"))
            reason = failure.reason
            error = "truncated_utf8" if reason == "unexpected end of data" else "invalid_utf8"
            byte = failure.start if reason == "invalid start byte" else failure.end
        path = self.root / name
        path.write_bytes(data)
        arguments = ["--", name] if after_terminator else [name]
        result = run([self.executable, *arguments], cwd=self.root, capture_output=True, timeout=12)
        self.assertEqual(result.returncode, 65 if error else 0, (data[-32:], result))
        self.assertEqual(result.stdout if error else result.stderr, b"")
        self.assertEqual(json.loads(result.stderr if error else result.stdout),
                         dict(scalars=scalars, error=error, byte=byte))
        self.assertEqual(path.read_bytes(), data)

    def test_counts_scalars_and_locates_errors_like_an_independent_decoder(self):
        random = Random(44)
        for case in (b"", b"\x00", b"\xef\xbb\xbf", b"a\xc0\xaf", b"\xed\xa0\x80",
                     b"\xf4\x90\x80\x80", b"ab\xe2\x82", b"\xc2\xa2\xf0\xa0a",
                     "\x00\u0080\u07ff\u0800\ud7ff\ue000\U00010000\U0010ffff".encode()):
            self.check_report(case)
        for _ in range(32):
            valid = "".join(chr(random.choice((random.randrange(0xD800),
                            random.randrange(0xE000, 0x110000))))
                            for _ in range(random.randrange(0, 24))).encode()
            self.check_report(valid)
            self.check_report(valid + random.randbytes(random.randrange(1, 28)))

    def test_flows_across_file_windows_and_accepts_a_dash_prefixed_path(self):
        # Put each possible split of a four-byte scalar at the 128 KiB window.
        for prefix in (131069, 131070, 131071):
            ascii_prefix = b"x" * prefix
            self.check_report(ascii_prefix + "𝄞é".encode())
            self.check_report(ascii_prefix + b"\xf0\x9d\x84x")
            self.check_report(ascii_prefix + b"\xf0\x9d\x84")
        self.check_report(b"a", name="-data", after_terminator=True)

    def test_structured_json_checks_single_evaluation_and_escapes_typed_fields(self):
        graph = self.root / "json-fields.spg.json"
        e = GraphEdits()
        alternate = e.node("byte_buffer", name="unexpected")
        noise = e.node("append_text", buffer=alternate, text="unexpected")
        print_noise = e.node("write_stream", buffer=alternate, stream="stdout")
        fallback = e.node("function", name="present_only", params=[], returns="i32",
                          body=e.node("block", statements=[alternate, noise, print_noise]),
                          result=e.integer(-7))
        selected = e.node("choice_variant", name='x"é', code=9)
        choice = e.node("choice_type", name="variant", variants=[selected])
        entry_flag = e.node("parameter", name="show", ty="bool")
        buffer = e.node("byte_buffer", name="json")
        fields = [
            dict(name='text"é', value=e.node("choose", choice=choice, variant=selected)),
            dict(name="large", value=e.node("size", value=str(2**64-1))),
            dict(name="flag", value=e.read(entry_flag)),
            dict(name="maybe", when=e.read(entry_flag),
                 value=e.node("call", function=fallback, args=[])),
            dict(name="absent"),
        ]
        writer = e.node("append_json_line", buffer=buffer, fields=fields)
        output = e.node("write_stream", buffer=buffer, stream="stdout")
        entry = e.node("function", name="entry", params=[entry_flag], returns="i32",
                       body=e.node("block", statements=[buffer, writer, output]),
                       result=e.integer(0))
        for mode in (False, True):
            row = {'text"é': 'x"é', "large": 2**64-1, "flag": mode,
                   "maybe": -7 if mode else None, "absent": None}
            expected = ("unexpected" if mode else "") + json.dumps(
                row, ensure_ascii=False, separators=(",", ":")) + "\n"
            e.node("requirement", statement="Write ordered JSON values", targets=[entry],
                   retained=True, inputs=[mode], exit_code=0, streams=dict(stdout=expected, stderr=""))
        e.requests.append(dict(op="set_entry", entry=entry))
        e.commit(self.compiler, graph)
        reply, report = call(self.compiler, graph, "verify", dict(strict=True))
        self.assertFalse(reply["isError"], report)
        baseline = graph.read_bytes()
        duplicate = [*fields[:-1], dict(name="flag")]
        reply, refusal = call(self.compiler, graph, "apply", dict(revision=1, edits=[
            dict(op="replace", id=writer, node=dict(kind="append_json_line", buffer=buffer, fields=duplicate))]))
        self.assertTrue(reply["isError"], refusal)
        self.assertEqual(refusal["diagnostics"][0]["code"], "invalid_json_field")
        self.assertEqual(graph.read_bytes(), baseline)
