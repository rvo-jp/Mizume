"""Exercise representation-independent proof of one public folded counter."""

import ctypes
import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from benchmarks.file_folds.derive_coupled_join import function, get, record_value
from benchmarks.file_folds.derive_finite_join import condition
from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call, commit, git, regression_binary


def seed(binary, file, *, renamed=False, dropped=False, dependent=False, offset=0, shared=False):
    edit = GraphEdits()
    view = edit.node("parameter", name="data", ty="byte_view")
    root = edit.node("function", name="count", params=[view], returns="i32", body=1, result=1)
    fields = {
        name: edit.node("record_field", name=name, ty=ty)
        for name, ty in (("other", "i32"), ("mode", "bool"), ("count", "i32"))
    }
    if renamed:
        fields["tail"] = edit.node("record_field", name="tail", ty="bool")
    order = list(reversed(fields)) if renamed else list(fields)
    shape = edit.node("record_type", name="Progress" if renamed else "Lines", fields=[fields[x] for x in order])
    ty = {"record": shape}
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    counter = edit.node("let", name="count", ty="i32", value=get(edit, state, fields["count"]))

    def is_byte(number):
        return edit.binary("equal", edit.read(byte), edit.integer(number))

    def boolean(value):
        return edit.node("bool", value=value)

    prefix = []
    if dropped:
        count_this_byte = boolean(False)
    else:
        is_cr = get(edit, state, fields["mode"])
        if renamed:
            present = edit.node("let", name="had_cr", ty="bool", value=boolean(False))
            prefix.extend((present, condition(edit, is_cr, [], [
                edit.node("set", binding=present, value=boolean(True)),
            ])))
            is_cr = edit.read(present)
        count_this_byte = edit.binary("and", is_cr, is_byte(10))
    if dependent:
        can_count = edit.binary("equal", get(edit, state, fields["other"]), edit.integer(0))
        count_this_byte = edit.binary("and", count_this_byte, can_count)
    increment = edit.integer(1)
    change = edit.node("set", binding=counter, value=edit.binary("add", edit.read(counter), increment))
    if renamed:
        not_cr = edit.node("let", name="no_cr", ty="bool", value=boolean(True))
        prefix.extend((not_cr, condition(edit, is_byte(13), [
            edit.node("set", binding=not_cr, value=boolean(False)),
        ])))
        mode = edit.read(not_cr)
    else:
        mode = is_byte(13)
    output = {
        "count": edit.read(counter),
        "mode": mode,
        "other": edit.binary("bit_xor", get(edit, state, fields["other"]), edit.read(byte)),
    }
    tail_value = None
    if renamed:
        tail_value = edit.integer(88)
        output["tail"] = edit.binary("equal", edit.read(byte), tail_value)
    update_result = record_value(edit, shape, [fields[x] for x in order], [output[x] for x in order])
    step = function(edit, "byte", [state, byte], update_result, ty,
                    statements=[counter, *prefix, condition(edit, count_this_byte, [change])])
    fold, *_ = edit.byte_fold("summarize", step, ty)
    initials = {"mode": boolean(renamed), "count": edit.integer(offset), "other": edit.integer(0)}
    if renamed:
        initials["tail"] = boolean(False)
    initial = record_value(edit, shape, [fields[x] for x in order], [initials[x] for x in order])
    functions = [root, fold, step]
    exports = [root]
    if shared:
        source_view = edit.node("parameter", name="data", ty="byte_view")
        reduced = edit.node("call", function=fold, args=[initial, edit.read(source_view)])
        source = function(edit, "summary", [source_view], reduced, ty)
        functions.append(source)
        exports.append(source)
        result = edit.node("hole", ty="i32")
    else:
        reduced = edit.node("call", function=fold, args=[initial, edit.read(view)])
        result = edit.node("record_get", value=reduced, field=fields["count"])
    edit.requests.append(dict(op="replace", id=root, node=dict(kind="function", name="count",
                              params=[view], returns="i32",
                              body=edit.node("block", statements=[]), result=result)))
    edit.node("module", name="lines", functions=functions, exports=exports)
    if shared:
        requirement = edit.node("requirement", statement="Expose the numeric summary field",
                                targets=[root], retained=True,
                                delegation=dict(function=source, field=fields["count"]))
    boundary = edit.node("c_export", symbol="count", function=root,
                         signature={"params": ["const_u8_bytes"], "returns": "i32"})
    edit.node("requirement", statement="Retain the empty input result", targets=[boundary],
              retained=True, inputs=[[]], expected_result=offset)
    if shared:
        edit.requests.append(dict(op="implement_delegation", requirement=requirement))
    edit.commit(binary, file)
    return root, increment, tail_value

@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class ProjectedEquivalenceTests(unittest.TestCase):
    binary = regression_binary()

    def setup_branch(self, offset=0):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.graph = self.directory / "program.spg.json"
        self.root, _, _ = seed(self.binary, self.graph, offset=offset)
        git(self.directory, "init", "--quiet")
        self.base = commit(self.directory, "Approve the initial CRLF counter")
        self.approval = dict(op="insert", node=dict(kind="requirement", statement="Keep the public count",
                                                   targets=[self.root], retained=True,
                                                   preserve_result_from=self.base))

    def variant(self, **shape):
        fresh = self.directory / "candidate.spg.json"
        target, increment, tail = seed(self.binary, fresh, **shape)
        self.assertEqual(target, self.root)
        self.graph.write_bytes(fresh.read_bytes())
        fresh.unlink()
        return increment, tail

    def review(self):
        result, payload = call(self.binary, self.graph, "review", dict(
            base_commit=self.base, section="equivalence", target=self.root))
        self.assertFalse(result["isError"], payload)
        return payload["equivalence"]

    def deliver(self, revision, output, edits):
        return call(self.binary, self.graph, "deliver", dict(revision=revision, artifact="dylib",
                                                            output=library_name(output), edits=edits))

    def test_restructured_private_state_keeps_the_proof_on_a_later_release(self):
        maximum = 2**31 - 1
        self.setup_branch(offset=maximum)
        increment, tail = self.variant(renamed=True, offset=maximum, shared=True)
        self.assertEqual(self.review(), {"status": "equivalent"})
        result, first = self.deliver(1, "first", [self.approval])
        self.assertFalse(result["isError"], first)
        self.assertEqual(first["artifact"]["status"], "published")
        requirement, = first["verified_result_equivalence"]

        def replace(id, value):
            return dict(op="replace", id=id, node=dict(kind="i32", value=value))

        result, later = self.deliver(2, "later", [replace(tail, 99)])
        self.assertFalse(result["isError"], later)
        self.assertEqual(later["artifact"]["status"], "published")
        self.assertEqual(later["verified_result_equivalence"], [requirement])
        count = ctypes.CDLL(later["artifact"]["output"]).count
        count.argtypes = (ctypes.c_char_p, ctypes.c_size_t)
        count.restype = ctypes.c_int32
        self.assertEqual(count(b"a\r\nb", 4), -2**31)

        before = self.graph.read_bytes()
        result, failed = self.deliver(3, "regressed", [replace(increment, 2)])
        self.assertTrue(result["isError"], failed)
        issue, = failed["diagnostics"]
        self.assertEqual(issue["code"], "result_equivalence_failed")
        self.assertEqual(issue["result_equivalence"]["inputs"], [[13, 10]])
        self.assertEqual(self.graph.read_bytes(), before)
        self.assertFalse((self.directory / library_name("regressed")).exists())

    def test_detects_changes_and_refuses_an_unproved_projection(self):
        self.setup_branch()
        cases = (
            (dict(renamed=True, dropped=True), dict(status="different", inputs=[[13, 10]],
                                                  baseline_result=1, candidate_result=0),
             "result_equivalence_failed"),
            (dict(offset=3), dict(status="different", inputs=[[]], baseline_result=0, candidate_result=3),
             "result_equivalence_failed"),
            (dict(dependent=True), dict(status="inconclusive", reason="unproved_fold_projection"),
             "result_equivalence_unresolved"),
        )
        for shape, expected, code in cases:
            with self.subTest(shape=shape):
                self.variant(**shape)
                self.assertEqual(self.review(), expected)
                before = self.graph.read_bytes()
                result, failed = self.deliver(1, "rejected", [self.approval])
                self.assertTrue(result["isError"], failed)
                error, = failed["diagnostics"]
                self.assertEqual(error["code"], code)
                self.assertEqual(self.graph.read_bytes(), before)
                self.assertFalse((self.directory / library_name("rejected")).exists())
