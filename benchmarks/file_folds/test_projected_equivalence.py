"""Exercise representation-independent proof of one public folded counter."""

import ctypes
import json
import os
from pathlib import Path
from shutil import which
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.file_folds.derive_coupled_join import function, get, record_value
from benchmarks.file_folds.derive_finite_join import condition
from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call, commit, git, regression_binary


def seed(binary, file, *, renamed=False, dropped=False, dependent=False, offset=0, shared=False,
         deferred=False, solver_case=False):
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
    if solver_case:
        # This guard is true for all values but its nonlinear intermediate
        # is outside the exact affine interpreter's supported equations.
        same = edit.binary("bit_xor", get(edit, state, fields["other"]),
                           get(edit, state, fields["other"]))
        known = edit.binary("equal", same, edit.integer(0))
        count_this_byte = edit.binary("and", count_this_byte, known)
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
        if deferred:
            output["tail"] = count_this_byte
            count_this_byte = get(edit, state, fields["tail"])
        else:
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
    if deferred:
        report = edit.node("parameter", name="report", ty=ty)
        saved = edit.node("let", name="count", ty="i32", value=get(edit, report, fields["count"]))
        tail_value = edit.integer(1)
        moved = edit.node("set", binding=saved,
                          value=edit.binary("add", edit.read(saved), tail_value))
        finish = function(edit, "finish", [report], edit.read(saved), "i32",
                          statements=[saved, condition(edit, get(edit, report, fields["tail"]), [moved])])
        functions.append(finish)
        delegation = dict(function=source, project=finish)
    elif shared:
        delegation = dict(function=source, field=fields["count"])
    edit.requests.append(dict(op="replace", id=root, node=dict(kind="function", name="count",
                              params=[view], returns="i32",
                              body=edit.node("block", statements=[]), result=result)))
    edit.node("module", name="lines", functions=functions, exports=exports)
    if shared:
        requirement = edit.node("requirement", statement="Expose the numeric summary field",
                                targets=[root], retained=True,
                                delegation=delegation)
    boundary = edit.node("c_export", symbol="count", function=root,
                         signature={"params": ["const_u8_bytes"], "returns": "i32"})
    edit.node("requirement", statement="Retain the empty input result", targets=[boundary],
              retained=True, inputs=[[]], expected_result=offset)
    if shared:
        edit.requests.append(dict(op="implement_delegation", requirement=requirement))
    edit.commit(binary, file)
    return root, increment, tail_value


def flag_program(binary, file, renamed=False):
    edit = GraphEdits()
    data = edit.node("parameter", name="data", ty="byte_view")
    result = edit.node("hole", ty="bool")
    root = function(edit, "visible_flag", [data], result, "bool")
    counters = [("private_count", "i32"), ("reported_flag", "bool")]
    if renamed:
        counters.reverse()
    fields = {name: edit.node("record_field", name=name, ty=ty) for name, ty in counters}
    record = edit.node("record_type", name="Work", fields=list(fields.values()))
    ty = {"record": record}
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    marker = edit.integer(13)
    matches = edit.binary("equal", edit.read(byte), marker)
    tally = get(edit, state, fields["private_count"])
    values = {"private_count": edit.binary("add", tally, edit.read(byte)), "reported_flag": matches}
    transition = record_value(edit, record, fields.values(), (values[name] for name in fields))
    update = function(edit, "next_byte", [state, byte], transition, ty)
    fold_seed = edit.node("parameter", name="initial", ty=ty)
    fold_bytes = edit.node("parameter", name="bytes", ty="byte_view")
    fold = function(edit, "walk", [fold_seed, fold_bytes], edit.node("hole", ty=ty), ty)
    seed = {"private_count": edit.integer(42), "reported_flag": edit.node("bool", value=False)}
    initial = record_value(edit, record, fields.values(), (seed[name] for name in fields))
    summary_data = edit.node("parameter", name="data", ty="byte_view")
    final = edit.node("call", function=fold, args=[initial, edit.read(summary_data)])
    summary = function(edit, "summary", [summary_data], final, ty)
    functions = [root, update, fold, summary]
    if renamed:
        report = edit.node("parameter", name="report", ty=ty)
        select = function(edit, "finish", [report], get(edit, report, fields["reported_flag"]), "bool")
        functions.append(select)
        projection = dict(function=summary, project=select)
    else:
        projection = dict(function=summary, field=fields["reported_flag"])
    edit.node("module", name="flags", functions=functions, exports=[root, summary])
    contract = edit.node("requirement", statement="Expose the last byte classification",
                         targets=[root], retained=True, delegation=projection)
    edit.requests.extend((dict(op="implement_byte_fold", function=fold, update=update),
                          dict(op="implement_delegation", requirement=contract)))
    edit.commit(binary, file)
    return root, marker


def position_program(binary, source, relative=False):
    edit = GraphEdits()
    payload = edit.node("parameter", name="data", ty="byte_view")
    length_field = edit.node("record_field", name="length", ty="i32")
    end_field = edit.node("record_field", name="last_lf", ty="i32")
    fields_out = [length_field, end_field]
    record_out = edit.node("record_type", name="Report", fields=fields_out)
    public_ty = {"record": record_out}
    root = function(edit, "position", [payload], edit.node("hole", ty=public_ty), public_ty)
    cursor = edit.node("record_field", name="cursor", ty="i32")
    stored = edit.node("record_field", name="distance" if relative else "position", ty="i32")
    fields = [cursor, stored] if relative else [stored, cursor]
    record = edit.node("record_type", name="Progress", fields=fields)
    ty = {"record": record}
    prior = edit.node("parameter", name="prior", ty=ty)
    byte, = edit.parameters(("byte",))
    marker = edit.integer(10)
    match_lf = edit.binary("equal", edit.read(byte), marker)

    def increment(field):
        return edit.binary("add", get(edit, prior, field), edit.integer(1))

    retained = increment(stored) if relative else get(edit, prior, stored)
    position = edit.node("let", name="position", ty="i32", value=retained)
    captured = edit.integer(0) if relative else increment(cursor)
    update_value = edit.node("set", binding=position, value=captured)
    updated = {cursor: increment(cursor), stored: edit.read(position)}
    step = function(edit, "step", [prior, byte],
                    record_value(edit, record, fields, [updated[id] for id in fields]), ty,
                    statements=[position, condition(edit, match_lf, [update_value])])
    fold, *_ = edit.byte_fold("fold", step, ty)
    seed = record_value(edit, record, fields, [edit.integer(0), edit.integer(0)])
    initial = None
    if relative:
        initial = function(edit, "initial", [], seed, ty)
        seed = edit.node("call", function=initial, args=[])
    data = edit.node("parameter", name="data", ty="byte_view")
    walked = edit.node("call", function=fold, args=[seed, edit.read(data)])
    summary = function(edit, "summary", [data], walked, ty)
    report = edit.node("parameter", name="report", ty=ty)
    stored_result = get(edit, report, stored)
    if relative:
        end = edit.binary("subtract", get(edit, report, cursor), stored_result)
    else:
        end = stored_result
    viewed = record_value(edit, record_out, fields_out, [get(edit, report, cursor), end])
    finish = function(edit, "report", [report], viewed, public_ty)
    helpers = [root, step, fold, summary, finish]
    if initial is not None:
        helpers.append(initial)
    edit.node("module", name="positions", functions=helpers, exports=[root, summary])
    rule = edit.node("requirement", statement="Return length and last recorded position", targets=[root],
                     retained=True, delegation=dict(function=summary, project=finish))
    edit.requests.append(dict(op="implement_delegation", requirement=rule))
    edit.commit(binary, source)
    return root, marker, record_out, fields_out

def domain_report(binary, graph):
    edit = GraphEdits()
    valid = edit.node("record_field", name="accepted", ty="bool")
    count = edit.node("record_field", name="length", ty="i32")
    record = edit.node("record_type", name="Report", fields=[valid, count])
    shape = dict(record=record)
    state = edit.node("parameter", name="state", ty=shape)
    byte, = edit.parameters(("octet",))
    threshold = edit.integer(128)
    increment = edit.integer(1)
    accepted = edit.binary("and", get(edit, state, valid),
                           edit.binary("less_than", edit.read(byte), threshold))
    tally = edit.binary("add", get(edit, state, count), increment)
    step = function(edit, "step", [state, byte],
                    record_value(edit, record, [valid, count], (accepted, tally)), shape)
    initial = function(edit, "initial", [], record_value(edit, record, [valid, count], (
        edit.node("bool", value=True), edit.integer(0))), shape)
    walk, *_ = edit.byte_fold("walk", step, shape)
    view = edit.node("parameter", name="view", ty="byte_view")
    seed = edit.node("call", function=initial, args=[])
    called = edit.node("call", function=walk, args=[seed, edit.read(view)])
    report = function(edit, "report", [view], called, shape)
    input_, output = [edit.node("parameter", name=name, ty="path") for name in ("data", "output")]
    entry = function(edit, "inspect", [input_, output], edit.node("hole", ty="i32"), "i32")
    edit.node("module", name="scan", functions=[step, initial, walk, report, entry], exports=[report, entry])
    edit.requests.append(dict(op="set_entry", entry=entry))
    delegation = edit.node("requirement", statement="Render the report for valid bytes", retained=True,
        targets=[entry], delegation=dict(function=report, max_buffer_bytes=256,
            output=dict(accept=valid, fields=[count])))
    edit.node("requirement", statement="Report the length of the known valid example", retained=True,
        targets=[entry], inputs=["data", "output"], exit_code=0,
        files=dict(setup=dict(data="A"), expect=dict(output="1\n")))
    edit.requests.append(dict(op="implement_delegation", requirement=delegation))
    edit.commit(binary, graph)
    return report, valid, count, threshold, increment


class ProjectedEquivalenceTests(unittest.TestCase):
    binary = regression_binary()

    def setup_branch(self, offset=0, solver_case=False):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.graph = self.directory / "program.spg.json"
        self.root, _, _ = seed(self.binary, self.graph, offset=offset, solver_case=solver_case)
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

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "checks a mixed proof")
    def test_restructured_private_state_keeps_the_proof_on_a_later_release(self):
        maximum = 2**31 - 1
        self.setup_branch(offset=maximum, solver_case=True)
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

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "checks the solver fallback")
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


    def test_retains_boolean_result_and_finds_a_one_byte_difference(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()
        self.graph = self.directory / "program.spg.json"
        self.root, _ = flag_program(self.binary, self.graph)
        git(self.directory, "init", "--quiet")
        self.base = commit(self.directory, "Approve the initial classification")
        changed = self.directory / "changed.spg.json"
        target, marker = flag_program(self.binary, changed, renamed=True)
        self.assertEqual(target, self.root)
        self.graph.write_bytes(changed.read_bytes())
        approval = dict(op="insert", node=dict(kind="requirement", statement="Keep classification",
                                               retained=True, targets=[self.root],
                                               preserve_result_from=self.base))
        reply, receipt = call(self.binary, self.graph, "apply", dict(revision=1, verify=True, edits=[approval]))
        self.assertFalse(reply["isError"], receipt)
        self.assertEqual(len(receipt["verified_result_equivalence"]), 1)
        before = self.graph.read_bytes()
        fault = dict(op="replace", id=marker, node=dict(kind="i32", value=90))
        reply, failure = call(self.binary, self.graph, "apply", dict(revision=2, verify=True, edits=[fault]))
        self.assertTrue(reply["isError"], failure)
        diagnostic, = failure["diagnostics"]
        self.assertEqual(diagnostic["code"], "result_equivalence_failed")
        proof = diagnostic["result_equivalence"]
        self.assertEqual((proof["inputs"], proof["baseline_result"], proof["candidate_result"]),
                         ([[13]], True, False))
        self.assertEqual(self.graph.read_bytes(), before)


    def test_finalization_can_emit_a_previously_counted_event(self):
        self.setup_branch(offset=2**31 - 1)
        _, finish = self.variant(renamed=True, deferred=True, offset=2**31 - 1, shared=True)
        self.assertEqual(self.review(), {"status": "equivalent"})
        result, first = self.deliver(1, "deferred", [self.approval])
        self.assertFalse(result["isError"], first)
        self.assertEqual(first["artifact"]["status"], "published")
        baseline = self.graph.read_bytes()
        wrong_finish = dict(op="replace", id=finish, node=dict(kind="i32", value=0))
        result, refused = self.deliver(2, "bad-finish", [wrong_finish])
        self.assertTrue(result["isError"], refused)
        issue, = refused["diagnostics"]
        self.assertEqual(issue["code"], "result_equivalence_failed")
        self.assertEqual(issue["result_equivalence"]["inputs"], [[13, 10]])
        self.assertEqual(issue["result_equivalence"]["baseline_result"], -(2**31))
        self.assertEqual(issue["result_equivalence"]["candidate_result"], 2**31 - 1)
        self.assertEqual(self.graph.read_bytes(), baseline)


    def test_absolute_position_survives_a_switch_to_distance_without_z3(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()
        self.graph = self.directory / "program.spg.json"
        self.root, _, record, fields = position_program(self.binary, self.graph)
        git(self.directory, "init", "--quiet")
        self.base = commit(self.directory, "Approve the absolute position")
        candidate = self.directory / "relative.spg.json"
        target, marker, rec, exposed = position_program(self.binary, candidate, relative=True)
        self.assertEqual((target, rec, exposed), (self.root, record, fields))
        self.graph.write_bytes(candidate.read_bytes())
        approval = dict(op="insert", node=dict(kind="requirement", statement="Keep reporting the position",
                                               retained=True, targets=[self.root],
                                               preserve_result_from=self.base))
        with patch.dict(os.environ, {"MIZUME_Z3": str(self.directory / "unavailable-z3")}):
            self.assertEqual(self.review(), {"status": "equivalent"})
            reply, receipt = call(self.binary, self.graph, "apply", dict(revision=1, verify=True, edits=[approval]))
            self.assertFalse(reply["isError"], receipt)
            self.assertEqual(len(receipt["verified_result_equivalence"]), 1)
            before = self.graph.read_bytes()
            fault = dict(op="replace", id=marker, node=dict(kind="i32", value=90))
            reply, failure = call(self.binary, self.graph, "apply", dict(revision=2, verify=True, edits=[fault]))
        self.assertTrue(reply["isError"], failure)
        issue, = failure["diagnostics"]
        self.assertEqual(issue["code"], "result_equivalence_failed")
        mismatch = issue["result_equivalence"]
        self.assertEqual(mismatch["inputs"], [[10]])
        for key, end in (("baseline_result", 1), ("candidate_result", 0)):
            self.assertEqual(mismatch[key], {"record": record, "fields": {str(fields[0]): 1, str(fields[1]): end}})
        self.assertEqual(self.graph.read_bytes(), before)

    def test_approves_one_field_without_a_second_public_function(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()
        self.graph = self.directory / "program.spg.json"
        target, marker, _, (length, end) = position_program(self.binary, self.graph)
        git(self.directory, "init", "--quiet")
        baseline = commit(self.directory, "Approve the report")

        def approval(field):
            return dict(kind="requirement", statement="Keep this public observation",
                        retained=True, targets=[target], preserve_result_from=dict(commit=baseline, field=field))

        change = dict(op="replace", id=marker, node=dict(kind="i32", value=90))
        with patch.dict(os.environ, {"MIZUME_Z3": str(self.directory / "unavailable-z3")}):
            reply, allowed = call(self.binary, self.graph, "apply", dict(
                revision=1, verify=True, edits=[change, dict(op="insert", node=approval(length))]))
            self.assertFalse(reply["isError"], allowed)
            kept, = allowed["verified_result_equivalence"]
            before = self.graph.read_bytes()
            reply, rejected = call(self.binary, self.graph, "apply", dict(
                revision=2, verify=True, edits=[dict(op="insert", node=approval(end))]))
            self.assertTrue(reply["isError"], rejected)
            issue, = rejected["diagnostics"]
            self.assertEqual(issue["code"], "result_equivalence_failed")
            proof = issue["result_equivalence"]
            self.assertEqual((proof["field"], proof["inputs"], proof["baseline_result"], proof["candidate_result"]),
                             (end, [[10]], 1, 0))
            reply, changed = call(self.binary, self.graph, "apply", dict(
                revision=2, verify=True, edits=[dict(op="replace", id=kept, node=approval(end))]))
            self.assertTrue(reply["isError"], changed)
            self.assertEqual(changed["diagnostics"][0]["code"], "retained_requirement")
            self.assertEqual(self.graph.read_bytes(), before)

            restored = dict(op="replace", id=marker, node=dict(kind="i32", value=10))
            reply, both = call(self.binary, self.graph, "apply", dict(
                revision=2, verify=True, edits=[restored, dict(op="insert", node=approval(end))]))
            self.assertFalse(reply["isError"], both)
            self.assertEqual(len(both["verified_result_equivalence"]), 2)
            self.assertIn(kept, both["verified_result_equivalence"])

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_scalar_record_proof_selects_a_field(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()
        self.graph = self.directory / "program.spg.json"
        edit = GraphEdits()
        value, = edit.parameters(("value",))
        fields = [edit.node("record_field", name=name, ty="i32") for name in ("first", "second")]
        record = edit.node("record_type", name="Report", fields=fields)
        plus = edit.integer(1)
        a = edit.binary("add", edit.read(value), plus)
        b = edit.binary("subtract", edit.read(value), edit.integer(1))
        report = function(edit, "report", [value], record_value(edit, record, fields, (a, b)), {"record": record})
        edit.node("module", name="reports", functions=[report], exports=[report])
        edit.commit(self.binary, self.graph)
        git(self.directory, "init", "--quiet")
        approved = commit(self.directory, "Approve the scalar report")

        def protection(field):
            return dict(op="insert", node=dict(kind="requirement", statement="Keep the selected scalar",
                       targets=[report], retained=True, preserve_result_from=dict(commit=approved, field=field)))

        change = dict(op="replace", id=plus, node=dict(kind="i32", value=2))
        reply, receipt = call(self.binary, self.graph, "apply", dict(
            revision=1, verify=True, edits=[change, protection(fields[1])]))
        self.assertFalse(reply["isError"], receipt)
        before = self.graph.read_bytes()
        reply, refusal = call(self.binary, self.graph, "apply", dict(
            revision=2, verify=True, edits=[protection(fields[0])]))
        self.assertTrue(reply["isError"], refusal)
        proof = refusal["diagnostics"][0]["result_equivalence"]
        self.assertEqual(proof["field"], fields[0])
        x, = proof["inputs"]
        for name, offset in (("baseline_result", 1), ("candidate_result", 2)):
            self.assertEqual(proof[name], (x + offset + 2**31) % 2**32 - 2**31)
        self.assertEqual(self.graph.read_bytes(), before)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_scalar_domain_protects_old_results_at_unsigned_width(self):
        with TemporaryDirectory() as path:
            root = Path(path).resolve()
            graph = root / "program.spg.json"
            edits = GraphEdits()
            accepted = edits.node("record_field", name="accepted", ty="bool")
            length = edits.node("record_field", name="length", ty="size")
            record = edits.node("record_type", name="PublicBounds", fields=[accepted, length])
            candidate = edits.node("parameter", name="length", ty="size")
            threshold = edits.node("size", value=str(2**63))
            step = edits.node("size", value=0)
            supported = edits.binary("size_less_than", edits.read(candidate), threshold)
            carried = edits.binary("size_add", edits.read(candidate), step)
            result = record_value(edits, record, [accepted, length], (supported, carried))
            function_id = function(edits, "bounds", [candidate], result, {"record": record})
            edits.node("module", name="bounds_api", functions=[function_id], exports=[function_id])
            edits.commit(self.binary, graph)
            git(root, "init", "--quiet")
            approved = commit(root, "Approve previous unsigned input bounds")

            wider = dict(op="replace", id=threshold, node=dict(kind="size", value=str(2**63 + 1)))
            protect = dict(op="insert", node=dict(kind="requirement", statement="Preserve prior accepted lengths",
                retained=True, targets=[function_id], preserve_result_from=dict(commit=approved,
                    domain=dict(direction="extend", accept=accepted))))
            # New public fields and physical reordering are outside the approved observation.
            new_field = edits.next_id
            expanded = [
                dict(op="insert", node=dict(kind="record_field", name="version", ty="i32")),
                dict(op="insert", node=dict(kind="i32", value=2)),
                dict(op="replace", id=record, node=dict(kind="record_type", name="PublicBounds",
                                                        fields=[length, new_field, accepted])),
                dict(op="replace", id=result, node=dict(kind="record_value", record=record, fields=[
                    dict(field=length, value=carried), dict(field=new_field, value=new_field + 1),
                    dict(field=accepted, value=supported),
                ])),
            ]
            reply, receipt = call(self.binary, graph, "apply", dict(revision=1, verify=True,
                                  edits=[wider, *expanded, protect]))
            self.assertFalse(reply["isError"], receipt)
            self.assertEqual(len(receipt["verified_result_equivalence"]), 1)
            before = graph.read_bytes()

            inverse = dict(base_commit=approved, section="equivalence", target=function_id,
                           domain=dict(direction="restrict", accept=accepted, fields=[]))
            reply, observed = call(self.binary, graph, "review", inverse)
            self.assertFalse(reply["isError"], observed)
            proof = observed["domain_compatibility"]
            self.assertEqual(proof["status"], "different", proof)
            self.assertEqual(proof["inputs"], [{"size": str(2**63)}], proof)

            changed = dict(op="replace", id=step, node=dict(kind="size", value=1))
            reply, refusal = call(self.binary, graph, "apply", dict(revision=2, verify=True, edits=[changed]))
            self.assertTrue(reply["isError"], refusal)
            issue, = refusal["diagnostics"]
            self.assertEqual(issue["code"], "result_equivalence_failed", issue)
            proof = issue["result_equivalence"]
            (input_,) = proof["inputs"]
            self.assertLess(int(input_["size"]), 2**63)
            for output, offset in (("baseline_result", 0), ("candidate_result", 1)):
                self.assertEqual(int(proof[output]["fields"][str(length)]["size"]), int(input_["size"]) + offset)
            self.assertEqual(graph.read_bytes(), before)

    def test_domain_extension_uses_old_acceptance_and_an_independent_format_check(self):
        with TemporaryDirectory() as path:
            root = Path(path).resolve()
            graph = root / "program.spg.json"
            function, accepted, count, threshold, increment = domain_report(self.binary, graph)
            git(root, "init", "--quiet")
            assumed = graph.read_bytes()
            baseline = commit(root, "Approve the initial byte language")
            change = dict(op="replace", id=threshold, node=dict(kind="i32", value=248))
            reply, receipt = call(self.binary, graph, "apply", dict(revision=1, edits=[change]))
            self.assertFalse(reply["isError"], receipt)
            allowed = graph.read_bytes()
            format_commit = commit(root, "Approve the expanded byte language")
            direction = dict(accept=accepted, direction="extend")
            compare = dict(base_commit=baseline, section="equivalence", target=function, domain=direction)

            def approve(estimate):
                return dict(kind="requirement", statement="Keep the approved observation", retained=True,
                            targets=[function], preserve_result_from=estimate)

            compare_as = dict(commit=baseline, domain=direction)
            spec = approve(compare_as)
            checks = [dict(op="insert", node=spec),
                      dict(op="insert", node=approve(dict(commit=format_commit, field=accepted)))]

            with patch.dict(os.environ, {"MIZUME_Z3": str(root / "missing-z3")}):
                graph.write_bytes(assumed)
                reply, review = call(self.binary, graph, "review", compare | dict(
                    base_commit=format_commit, domain=dict(accept=accepted, direction="restrict")))
                self.assertFalse(reply["isError"], review)
                self.assertEqual(review["domain_compatibility"]["status"], "equivalent", review)
                graph.write_bytes(allowed)

                reply, published = call(self.binary, graph, "deliver", dict(
                    revision=2, edits=checks, output="published"))
                self.assertFalse(reply["isError"], published)
                kept, grammar_check = published["verified_result_equivalence"]
                before = graph.read_bytes()

                bypass = dict(op="insert", node=approve(baseline))
                reply, refusal = call(self.binary, graph, "deliver", dict(
                    revision=3, edits=[bypass], output="exact"))
                self.assertTrue(reply["isError"], refusal)
                issue, = refusal["diagnostics"]
                self.assertNotIn(issue["result_equivalence"]["requirement"], [kept, grammar_check])
                self.assertEqual(graph.read_bytes(), before)

                out_of_scope = dict(op="replace", id=threshold, node=dict(kind="i32", value=256))
                reply, refusal = call(self.binary, graph, "deliver", dict(
                    revision=3, edits=[out_of_scope], output="regression"))
                self.assertTrue(reply["isError"], refusal)
                issue, = refusal["diagnostics"]
                mismatch = issue["result_equivalence"]
                self.assertEqual(mismatch["requirement"], grammar_check, issue)
                self.assertEqual(mismatch["inputs"], [[248]], issue)
                self.assertEqual(graph.read_bytes(), before)
                self.assertFalse((root / "regression").exists())

                narrowed = dict(op="replace", id=threshold, node=dict(kind="i32", value=96))
                reply, refusal = call(self.binary, graph, "deliver", dict(
                    revision=3, edits=[narrowed], output="narrow"))
                self.assertTrue(reply["isError"], refusal)
                failure = next(item["result_equivalence"] for item in refusal["diagnostics"]
                               if item.get("result_equivalence", {}).get("requirement") == kept)
                self.assertEqual(failure["inputs"], [[96]], refusal)
                self.assertEqual(graph.read_bytes(), before)

                wrong_count = dict(op="replace", id=increment, node=dict(kind="i32", value=2))
                reply, draft = call(self.binary, graph, "apply", dict(revision=3, edits=[wrong_count]))
                self.assertFalse(reply["isError"], draft)
                reply, review = call(self.binary, graph, "review", compare)
                self.assertFalse(reply["isError"], review)
                mismatch = review["domain_compatibility"]
                self.assertEqual(mismatch["inputs"], [[0]], review)
                self.assertEqual((mismatch["baseline_result"]["fields"][str(count)],
                                  mismatch["candidate_result"]["fields"][str(count)]), (1, 2))

    def test_file_projection_reuses_the_view_report_and_rejects_a_different_seed(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()
        self.graph = self.directory / "program.spg.json"
        view, _, record, (_, last_lf) = position_program(self.binary, self.graph, relative=True)
        snapshot = json.loads(self.graph.read_text())
        nodes = snapshot["nodes"]
        module_id, module = next((int(id), node) for id, node in nodes.items() if node["kind"] == "module")
        edit = GraphEdits(1, snapshot["next_id"])
        path = edit.node("parameter", name="data", ty="path")
        output = dict(record=record)
        hole = edit.node("hole", ty=output)
        file = function(edit, "position_file", [path], hole, output)
        edit.requests.append(dict(op="replace", id=module_id, node=module | dict(
            functions=[*module["functions"], file], exports=[*module["exports"], file])))
        requirement = edit.node("requirement", statement="Use the same definition for the file report",
                                retained=True, targets=[file],
                                delegation=dict(function=view, max_buffer_bytes=1))
        input_ = edit.node("parameter", name="input", ty="path")
        report = edit.node("call", function=file, args=[edit.read(input_)])
        entry = function(edit, "read_file", [input_], edit.node("record_get", value=report, field=last_lf), "i32")
        edit.requests.append(dict(op="set_entry", entry=entry))
        edit.node("requirement", statement="Report the second octet as the last LF", retained=True,
                  targets=[entry], inputs=["file"], exit_code=2, files=dict(setup=dict(file=[120, 10])))
        edit.commit(self.binary, self.graph)
        reply, accepted = call(self.binary, self.graph, "deliver", dict(revision=2, output="report",
            edits=[dict(op="implement_delegation", requirement=requirement)]))
        self.assertFalse(reply["isError"], accepted)
        self.assertEqual(accepted["refactorings"][0]["implemented_wrappers"], 1)
        current = self.graph.read_bytes()
        snapshot = json.loads(current)
        nodes = snapshot["nodes"]
        generated = nodes[str(hole)]
        fold = nodes[str(generated["args"][0])]
        initial = nodes[str(fold["initial"])]
        self.assertEqual(nodes[str(initial["function"])]["name"], "initial")
        data = self.directory / "data"
        data.write_bytes(b"a\nb\ncd")
        native = run([accepted["artifact"]["output"], data], capture_output=True, timeout=10)
        self.assertEqual(native.returncode, 4, native)

        changed = GraphEdits(snapshot["revision"], snapshot["next_id"])
        original = nodes[str(initial["function"])]
        seed = nodes[str(original["result"])]
        fields = [slot["field"] for slot in seed["fields"]]
        wrong = record_value(changed, seed["record"], fields, (changed.integer(1), changed.integer(0)))
        other = function(changed, "different_initial", [], wrong, original["returns"])
        changed.requests.append(dict(op="replace", id=fold["initial"],
                                     node=dict(kind="call", function=other, args=[])))
        reply, refused = call(self.binary, self.graph, "apply", dict(revision=snapshot["revision"],
            edits=changed.requests[1:]))
        self.assertTrue(reply["isError"], refused)
        self.assertEqual(refused["diagnostics"][0]["code"], "delegation_mismatch", refused)
        self.assertEqual(self.graph.read_bytes(), current)

    def test_guarded_file_output_checks_where_each_field_is_written(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        graph = root / "program.spg.json"
        e = GraphEdits()
        total = e.node("record_field", name="total", ty="i32")
        accept = e.node("record_field", name="accept", ty="bool")
        record = e.node("record_type", name="Count", fields=[total, accept])
        ty = dict(record=record)
        state = e.node("parameter", name="state", ty=ty)
        octet, = e.parameters(("byte",))
        tally = e.binary("add", get(e, state, total), e.read(octet))
        valid = e.binary("equal", e.read(octet), e.integer(10))
        step = function(e, "step", [state, octet], record_value(e, record, [total, accept], (tally, valid)), ty)
        initial = record_value(e, record, [total, accept], (e.integer(0), e.node("bool", value=False)))
        initializer = function(e, "initial", [], initial, ty)
        walk_seed = e.node("parameter", name="seed", ty=ty)
        walk_view = e.node("parameter", name="view", ty="byte_view")
        walk = function(e, "walk", [walk_seed, walk_view], e.node("hole", ty=ty), ty)
        data = e.node("parameter", name="data", ty="byte_view")
        seed = e.node("call", function=initializer, args=[])
        result = e.node("call", function=walk, args=[seed, e.read(data)])
        report = function(e, "report", [data], result, ty)
        input_, output = [e.node("parameter", name=name, ty="path") for name in ("input", "output")]
        entry = function(e, "inspect", [input_, output], e.node("hole", ty="i32"), "i32")
        e.node("module", name="scan", functions=[step, initializer, walk, report, entry], exports=[report, entry])
        e.requests.append(dict(op="set_entry", entry=entry))
        requirement = e.node("requirement", statement="Write the selected total only on acceptance",
                             retained=True, targets=[entry], delegation=dict(function=report, max_buffer_bytes=1,
                                 output=dict(accept=accept, fields=[total])))
        e.node("requirement", statement="The only byte contributes its own value", retained=True,
               targets=[entry], inputs=["data", "report"], exit_code=0,
               files=dict(setup=dict(data=[10]), expect=dict(report="10\n")))
        e.commit(self.binary, graph)
        reply, accepted = call(self.binary, graph, "deliver", dict(revision=1, output="inspect",
            edits=[dict(op="implement_byte_fold", function=walk, update=step),
                   dict(op="implement_delegation", requirement=requirement)]))
        self.assertFalse(reply["isError"], accepted)
        committed = graph.read_bytes()
        nodes = json.loads(committed)["nodes"]
        result_field = next(node["value"] for node in nodes.values() if node["kind"] == "append_i32")
        opposite = nodes[str(result_field)]["value"]
        native = Path(accepted["artifact"]["output"])
        data, report = root / "data", root / "report"
        for blob, expected, output_bytes in ((b"a\n", 0, b"107\n"), (b"last", 65, b"former\n")):
            report.write_bytes(b"former\n")
            data.write_bytes(blob)
            execution = run([native, data, report], capture_output=True, timeout=10)
            self.assertEqual(execution.returncode, expected, execution)
            self.assertEqual(report.read_bytes(), output_bytes)
        edits = [dict(op="replace", id=result_field, node=dict(kind="i32", value=0)),
                 dict(op="remove", id=opposite)]
        reply, refused = call(self.binary, graph, "deliver", dict(revision=2, output="wrong", edits=edits))
        self.assertTrue(reply["isError"], refused)
        self.assertEqual(refused["diagnostics"][0]["code"], "delegation_mismatch", refused)
        self.assertEqual(graph.read_bytes(), committed)
        self.assertFalse((root / "wrong").exists())

        # A pure initializer can move without making the agent reconstruct the
        # file traversal or re-associate any of the output fields.
        snapshot = json.loads(committed)
        changes = GraphEdits(snapshot["revision"], snapshot["next_id"])
        replacement = function(changes, "shared_initial", [], record_value(
            changes, record, [total, accept], (changes.integer(0), changes.node("bool", value=False))), ty)
        module_id, module = next((int(id), node) for id, node in nodes.items() if node["kind"] == "module")
        changes.requests.extend([
            dict(op="replace", id=module_id, node=module | dict(functions=[*module["functions"], replacement])),
            dict(op="replace", id=seed, node=dict(kind="call", function=replacement, args=[])),
        ])
        upstream = changes.requests[1:]
        regenerate = dict(op="implement_delegation", requirement=requirement)
        for name, rejected in (("stale", upstream), ("tampered", [*upstream, *edits, regenerate])):
            reply, refusal = call(self.binary, graph, "deliver", dict(revision=2, output=name, edits=rejected))
            self.assertTrue(reply["isError"], refusal)
            self.assertEqual(refusal["diagnostics"][0]["code"], "delegation_mismatch", refusal)
            self.assertEqual(graph.read_bytes(), committed)
            self.assertFalse((root / name).exists())

        reply, refreshed = call(self.binary, graph, "deliver", dict(
            revision=2, output="refresh", edits=[*upstream, regenerate]))
        self.assertFalse(reply["isError"], refreshed)
        self.assertEqual(refreshed["refactorings"][0]["implemented_wrappers"], 1)
        repaired = json.loads(graph.read_bytes())["nodes"]
        self.assertEqual(repaired[str(entry)], nodes[str(entry)])
        folded = next(node for node in repaired.values() if node["kind"] == "fold_file")
        self.assertEqual(repaired[str(folded["initial"])]["function"], replacement)
        data.write_bytes(b"a\n")
        execution = run([refreshed["artifact"]["output"], data, report], capture_output=True, timeout=10)
        self.assertEqual(execution.returncode, 0, execution)
        self.assertEqual(report.read_bytes(), b"107\n")

        reply, current = call(self.binary, graph, "apply", dict(revision=3, edits=[regenerate]))
        self.assertFalse(reply["isError"], current)
        self.assertEqual(current["refactorings"][0]["implemented_wrappers"], 0)
