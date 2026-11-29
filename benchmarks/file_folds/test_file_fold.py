"""Check native output, read budgets and callback restrictions for bounded file folds."""

import json
import os
from pathlib import Path
from shutil import which
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zlib import crc32

from benchmarks.compatibility.crc32c.crc32c_adoption import checksum as crc32c
from benchmarks.file_folds.derive_coupled_join import (
    EXCEPTION_BYTE as COUPLED_WITNESS_BYTE,
    EXCEPTION_STATE as COUPLED_WITNESS_STATE,
    function, get, record_value,
    reference as coupled_totals,
    seed as seed_coupled,
)
from benchmarks.file_folds.derive_crlf_join import boundary_case, observe as observe_crlf, seed as seed_crlf
from benchmarks.file_folds.derive_fold_lookup import seed as seed_lookup
from benchmarks.file_folds.derive_finite_join import (
    EXCEPTION_BYTE as FINITE_WITNESS_BYTE,
    EXCEPTION_COUNT as FINITE_WITNESS_COUNT,
    seed as seed_finite,
)
from benchmarks.file_folds.derive_variable_join import (
    HIDDEN_BYTE as AFFINE_WITNESS_BYTE,
    HIDDEN_STATE as AFFINE_WITNESS_STATE,
    INITIAL as AFFINE_INITIAL,
    MODE_CHANGE as AFFINE_MULTIPLIER_DELTA,
    reference as variable_fingerprint,
    seed as seed_variable,
)
from benchmarks.file_folds.file_fold_bundle import seed as seed_bundle
from benchmarks.file_folds.file_fold_schedule import POLYNOMIAL, file_checksum
from benchmarks.support import GraphEdits, call, git, regression_binary


class FileFoldTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.project = self.folder / "crc.spg.json"

    def seed(self, *, twice=False, buffers=None):
        e = GraphEdits()
        if buffers is None:
            buffers = [3, 2] if twice else [3]
        nodes = file_checksum(e, buffers)
        self.input, self.output = nodes["input"], nodes["output"]
        self.entry, self.step, self.module = nodes["entry"], nodes["step"], nodes["module"]
        self.fold = nodes["folds"][0]
        e.commit(self.binary, self.project)
        self.update = self.snapshot()[str(self.fold)]["update"]
        self.next_id = e.next_id

    def request(self, tool, **args):
        return call(self.binary, self.project, tool, args)

    def success(self, tool, **args):
        reply, result = self.request(tool, **args)
        self.assertFalse(reply["isError"], result)
        return result

    def refuse(self, code, **args):
        before = self.project.read_bytes()
        reply, result = self.request("apply", **args)
        self.assertTrue(reply["isError"], result)
        self.assertIn(code, {row["code"] for row in result["diagnostics"]}, result)
        self.assertEqual(self.project.read_bytes(), before)
        return result

    def snapshot(self):
        return json.loads(self.project.read_bytes())["nodes"]

    def native(self, program, source, expected_status, expected_crc=None):
        incoming, outgoing = self.folder / "input", self.folder / "output"
        incoming.unlink(missing_ok=True)
        if source is not None:
            incoming.write_bytes(source)
        outgoing.write_bytes(b"untouched")
        execution = run([self.folder / program, incoming.name, outgoing.name], cwd=self.folder,
                        capture_output=True, timeout=10)
        self.assertEqual(execution.returncode, expected_status, execution)
        if expected_crc is None:
            self.assertEqual(outgoing.read_bytes(), b"untouched")
        else:
            self.assertEqual(int(outgoing.read_text()) & 0xffffffff, expected_crc)
        self.assertEqual(incoming.read_bytes() if incoming.exists() else None, source)

    def test_finite_range_snapshots_its_bounds_and_can_run_inside_a_file_update(self):
        e = GraphEdits()
        state, octet = e.parameters(["state", "byte"])
        result = e.node("let", name="sum", ty="i32", value=e.read(state))
        last = e.node("let", name="end", ty="size", value=e.node("size", value=str(2**64-1)))
        index = e.node("parameter", name="index", ty="size")
        increment = e.node("set", binding=result, value=e.binary("add", e.read(result), e.read(octet)))
        shrink = e.node("set", binding=last, value=e.node("size", value=0))
        loop = e.node("for_range", index=index, start=e.node("size", value=str(2**64-3)),
                      end=e.read(last), body=e.node("block", statements=[increment, shrink]))
        final_result = e.read(result)
        step = e.node("function", name="doubled_byte", params=[state, octet], returns="i32",
                      body=e.node("block", statements=[result, last, loop]), result=final_result)

        path = e.node("parameter", name="source", ty="path")
        current, byte = e.parameters(["state", "byte"])
        update = e.node("call", function=step, args=[e.read(current), e.read(byte)])
        folded = e.node("fold_file", path=e.read(path), initial=e.integer(0),
                        state=current, byte=byte, update=update, max_buffer_bytes=2)
        entry = e.function("count", [path], folded)
        e.requests.append(dict(op="set_entry", entry=entry))
        for content, expected in ((b"", 0), (b"\x01\x02\x03", 12)):
            e.node("requirement", targets=[entry], retained=True,
                   statement="Use the original range upper bound, even after assignment",
                   inputs=["input"], exit_code=expected,
                   files=dict(setup=dict(input=list(content))))
        e.commit(self.binary, self.project)
        verified = self.success("verify", strict=True)
        self.assertEqual(len(verified["checks"]), 2, verified)
        self.refuse("binding_out_of_scope", revision=1, edits=[
            dict(op="replace", id=final_result, node=dict(kind="read", binding=index))])

    def test_finite_range_can_skip_forward_without_stalling_or_wrapping(self):
        e = GraphEdits()
        def size(value):
            return e.node("size", value=str(value))

        count = e.node("let", name="count", ty="i32", value=e.integer(0))
        loops = []
        last = 2**64-1
        for start, end, target in ((0, 17, 14), (16, 20, 0), (last-2, last, last)):
            index = e.node("parameter", name="position", ty="size")
            add = e.node("set", binding=count, value=e.binary("add", e.read(count), e.integer(1)))
            loops.append(e.node("for_range", start=size(start), end=size(end), index=index,
                                next=size(target), body=e.node("block", statements=[add])))
        entry = e.node("function", name="count_steps", params=[], returns="i32",
                       body=e.node("block", statements=[count,*loops]), result=e.read(count))
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", targets=[entry], retained=True, statement="Count visited positions",
               argv=[], exit_code=9)
        e.commit(self.binary, self.project)
        verified = self.success("verify", strict=True)
        self.assertTrue(verified["checks"][0]["passed"], verified)

    def test_fold_borrows_bounded_lines_across_read_windows(self):
        e = GraphEdits()
        path = e.node("parameter", name="source", ty="path")
        state, = e.parameters(["state"])
        line = e.node("parameter", name="text", ty="byte_view")
        size = e.node("view_len", view=e.read(line))
        count = e.binary("add", e.read(state), e.integer(1))
        update = e.binary("add", count, e.node("size_low_i32", value=size))
        path_value = e.read(path)
        seed = e.integer(0)
        fold = dict(kind="fold_file", path=path_value, initial=seed, state=state,
                    line=dict(binding=line, max_bytes=10), update=update, max_buffer_bytes=3)
        scan = e.node(**fold)
        entry = e.function("line_size", [path], scan)
        e.requests.append(dict(op="set_entry", entry=entry))
        for content, expected in ((b"", 0), (b"\n", 1), (b"\n\n", 2),
                                  (b"x\nYZ\r\np", 8), (b"0123456789\n", 11),
                                  (b"x" * 11 + b"\n", 65), (b"x" * 11, 65)):
            e.node("requirement", targets=[entry], retained=True,
                   statement="Process LF-separated line bytes with a size bound",
                   inputs=["input"], exit_code=expected, files=dict(setup=dict(input=list(content))))
        e.commit(self.binary, self.project)
        result = self.success("verify", strict=True)
        self.assertEqual(len(result["checks"]), 7, result)
        self.refuse("invalid_line_fold", revision=1, edits=[
            dict(op="replace", id=scan, node=dict(fold, line=dict(binding=line, max_bytes=8388609)))])
        self.refuse("invalid_fold_input", revision=1, edits=[
            dict(op="insert", node=dict(kind="parameter", name="byte", ty="i32")),
            dict(op="replace", id=scan, node=dict(fold, byte=e.next_id))])

    def test_line_capture_uses_a_borrowed_argument_and_a_snapshot_of_a_local(self):
        e = GraphEdits()
        path = e.node("parameter", name="input", ty="path")
        pattern = e.node("parameter", name="pattern", ty="byte_view")
        limit = e.node("let", name="limit", ty="i32", value=e.integer(2))
        view = e.node("parameter", name="line", ty="byte_view")
        captured_view = e.node("parameter", name="prefix", ty="byte_view")
        captured_limit = e.node("parameter", name="maximum", ty="i32")
        state, = e.parameters(["count"])

        count, line = e.node("parameter", name="count", ty="i32"), e.node("parameter", name="line", ty="byte_view")
        prefix = e.node("parameter", name="prefix", ty="byte_view")
        result = e.node("let", name="count", ty="i32", value=e.read(count))
        match = e.node("view_equal", left=e.read(line), right=e.read(prefix))
        step = e.node("set", binding=result, value=e.binary("add", e.read(count), e.integer(1)))
        decision = e.node("if", condition=match, then_block=e.node("block", statements=[step]),
                          else_block=e.node("block", statements=[]))
        tally = e.node("function", name="add_match", params=[count,line,prefix], returns="i32",
                       body=e.node("block", statements=[result,decision]), result=e.read(result))
        pattern_use = e.read(captured_view)
        update = e.node("call", function=tally, args=[e.read(state),e.read(view),pattern_use])
        stops = e.binary("equal", e.read(state), e.read(captured_limit))
        slotted = [{"binding": captured_view, "from": pattern},
                   {"binding": captured_limit, "from": limit}]
        fold = dict(kind="fold_file", path=e.read(path), initial=e.integer(0), state=state,
                    line=dict(binding=view,max_bytes=12,captures=slotted),
                    update=update,until=stops,max_buffer_bytes=4)
        scan = e.node(**fold)
        entry = e.node("function", name="search", params=[path, pattern], returns="i32",
                       body=e.node("block", statements=[limit]), result=scan)
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("command_line", entry=entry, help="search INPUT PATTERN\n")
        for needle, wanted in (("東京",2),("other",1),("",1)):
            e.node("requirement", targets=[entry], retained=True, statement="Count up to two exact matches",
                   argv=["input",needle], exit_code=wanted,
                   files=dict(setup=dict(input="東京\nother\n東京\n\n東京\n")))
        e.commit(self.binary, self.project)
        verified = self.success("verify", strict=True)
        self.assertEqual(len(verified["checks"]), 3, verified)
        self.refuse("binding_out_of_scope", revision=1, edits=[
            dict(op="replace", id=pattern_use, node=dict(kind="read", binding=pattern))])
        invalid = fold["line"] | {"captures": [slotted[0] | {"from": path}, slotted[1]]}
        self.refuse("invalid_line_capture", revision=1, edits=[
            dict(op="replace", id=scan, node=fold | {"line": invalid})])

    def test_line_selection_preserves_delimiters_and_discards_an_incomplete_write(self):
        e = GraphEdits()
        source = e.node("parameter", name="source", ty="path")
        destination = e.node("parameter", name="destination", ty="path")
        state, = e.parameters(["count"])
        line = e.node("parameter", name="line", ty="byte_view")
        update = e.binary("add", e.read(state), e.integer(1))
        first = e.node("view_byte", view=e.read(line), index=e.node("size", value=0))
        keeps_prefix = e.binary("equal", first, e.integer(ord("a")))
        has_predecessor = e.binary("less_than", e.integer(1), e.read(state))
        keep = e.binary("and", keeps_prefix, has_predecessor)
        accepted_count = e.integer(3)
        accept = e.binary("equal", e.read(state), accepted_count)
        reject_count = e.integer(12)
        reject = e.binary("equal", e.read(state), reject_count)
        fold = dict(kind="fold_file", path=e.read(source), initial=e.integer(0), state=state,
                    line=dict(binding=line, max_bytes=7), update=update, max_buffer_bytes=4,
                    output=dict(path=e.read(destination), max_bytes=5, keep_line=keep,
                                reject_when=reject, accept=accept))
        scan = e.node(**fold)
        entry = e.function("filter", [source,destination], scan)
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", statement="Allow only the declared read and write paths",
               targets=[entry], retained=True,
               allowed_file_effects=[dict(effect="read", parameter=source),
                                     dict(effect="write", parameter=destination)])
        cases = (
            (b"a\na\r\nax", 3, b"a\r\nax"),
            (b"a\n\nax", 3, b"ax"),
            (b"b\na\nx", 3, b"a\n"),
            (b"x\nxx\naaaaaa", 65, b"old"),
            (b"x\na\n", 65, b"old"),
            (b"x\na\nx\nabcdefgh", 65, b"old"),
        )
        for value, status, output in cases:
            e.node("requirement", targets=[entry], retained=True, statement="Replace only after a full valid scan",
                   inputs=["input","output"], exit_code=status,
                   files=dict(setup=dict(input=list(value),output="old"),
                              expect=dict(input=list(value),output=list(output))))
        e.commit(self.binary, self.project)
        verified = self.success("verify", strict=True)
        self.assertEqual(len(verified["checks"]), len(cases), verified)
        self.refuse("invalid_line_output", revision=1, edits=[
            dict(op="replace", id=scan, node=fold | {
                "output": fold["output"] | {"on_byte": [dict(value=e.next_id)]}}),
            dict(op="insert", node=dict(kind="i32", value=0))])
        self.refuse("file_path_not_allowed", revision=1, edits=[
            dict(op="replace", id=fold["output"]["path"], node=dict(kind="read", binding=source))])
        self.refuse("acceptance_failed", revision=1, verify=True, edits=[
            dict(op="replace", id=reject_count, node=dict(kind="i32", value=3))])

    def test_line_range_writes_borrowed_bytes_and_checks_its_bounds_before_replacement(self):
        e = GraphEdits()
        source = e.node("parameter", name="source", ty="path")
        destination = e.node("parameter", name="destination", ty="path")
        state, = e.parameters(["state"])
        line = e.node("parameter", name="line", ty="byte_view")
        first = e.node("view_byte", view=e.read(line), index=e.node("size",value=0))
        keep = e.binary("less_than", first, e.integer(ord("s")))
        start = e.node("size", value=2)
        end = e.node("view_len", view=e.read(line))
        fold = e.node("fold_file", path=e.read(source), initial=e.integer(0), state=state,
                      line=dict(binding=line,max_bytes=10), update=e.read(state),
                      max_buffer_bytes=4, output=dict(path=e.read(destination),
                          max_bytes=20, keep_line=keep, line_range=dict(start=start,end=end)))
        scan = e.node("discard", value=fold)
        entry = e.node("function", name="extract", params=[source,destination], returns="i32",
                       body=e.node("block", statements=[scan]), result=e.integer(0))
        e.requests.append(dict(op="set_entry", entry=entry))
        for original, code, selected in (
            (b"a1K\r\ns\nb300", 0, b"K\r\n00"),
            (b"a2\nb4\n", 0, b"\n\n"),
            (b"s\nx\n", 0, b""),
            (b"a1value\nb\n", 65, b"old"),
        ):
            e.node("requirement", statement="Use the selected range and original LF",
                   targets=[entry], retained=True, inputs=["input","output"], exit_code=code,
                   files=dict(setup=dict(input=list(original),output="old"),
                              expect=dict(input=list(original),output=list(selected))))
        e.commit(self.binary,self.project)
        verified = self.success("verify", strict=True)
        self.assertEqual(len(verified["checks"]), 4, verified)
        self.refuse("type_mismatch", revision=1, edits=[
            dict(op="replace", id=start, node=dict(kind="bool", value=False))])

    def test_custom_line_boundary_crosses_windows_and_refuses_invalid_offsets(self):
        e = GraphEdits()
        def parameter(name, ty):
            return e.node("parameter", name=name, ty=ty)
        def size(value):
            return e.node("size", value=value)
        def flag(value):
            return e.node("bool", value=value)
        def block(statements):
            return e.node("block", statements=statements)
        def branch(condition, yes, no=()):
            return e.node("if", condition=condition, then_block=block(yes), else_block=block(list(no)))
        def put(binding, value):
            return e.node("set", binding=binding, value=value)
        def let(name, ty, value):
            return e.node("let", name=name, ty=ty, value=value)
        def length(view):
            return e.node("view_len", view=e.read(view))
        def byte_is(binding, value):
            return e.binary("equal", e.read(binding), e.integer(value))

        offset = e.node("record_field", name="separator", ty="size")
        quote = e.node("record_field", name="inside_quotes", ty="bool")
        scan_result = e.node("record_type", name="boundary_result", fields=[quote, offset])
        previous = parameter("previous", {"record": scan_result})
        chunk = parameter("chunk", "byte_view")
        cursor = parameter("offset", "size")
        inside = let("inside", "bool", e.node("record_get", value=e.read(previous), field=quote))
        found = let("separator", "size", length(chunk))
        next_byte = let("next", "size", size(0))
        byte = let("byte", "i32", e.node("view_byte", view=e.read(chunk), index=e.read(cursor)))
        beyond_end = e.binary("size_add", length(chunk), size(1))
        toggle = branch(byte_is(byte, 34), [
            branch(e.read(inside), [put(inside, flag(False))], [put(inside, flag(True))]),
        ])
        stop = branch(e.binary("or", byte_is(byte, 10), byte_is(byte, 33)),
                      [put(found, e.read(cursor)), put(next_byte, length(chunk))])
        invalid = branch(byte_is(byte, 63),
                         [put(found, beyond_end), put(next_byte, length(chunk))])
        delimit = branch(e.read(inside), [], [stop, invalid])
        scan = e.node("for_range", index=cursor, start=size(0), end=length(chunk),
                      body=block([byte, toggle, delimit]), next=e.read(next_byte))
        boundary_value = e.node("record_value", record=scan_result, fields=[
            dict(field=quote, value=e.read(inside)), dict(field=offset, value=e.read(found)),
        ])
        finder = e.node("function", name="find_separator", params=[previous, chunk],
                        returns={"record": scan_result},
                        body=block([inside, found, next_byte, scan]), result=boundary_value)

        source = parameter("source", "path")
        destination = parameter("destination", "path")
        state = parameter("state", "i32")
        line = parameter("line", "byte_view")
        quote_state = parameter("quote_state", {"record": scan_result})
        window = parameter("window", "byte_view")
        initial = e.node("record_value", record=scan_result, fields=[
            dict(field=quote, value=flag(False)), dict(field=offset, value=size(0)),
        ])
        boundary = dict(state=quote_state, initial=initial, chunk=window,
                        update=e.node("call", function=finder, args=[e.read(quote_state), e.read(window)]),
                        offset=offset)
        operation = dict(kind="fold_file", path=e.read(source), initial=e.integer(0), state=state,
                         line=dict(binding=line, max_bytes=9, boundary=boundary), max_buffer_bytes=4,
                         update=e.binary("add", e.read(state), e.integer(1)),
                         output=dict(path=e.read(destination), max_bytes=20, keep_line=flag(True),
                                     line_range=dict(start=size(1), end=length(line))))
        fold = e.node(**operation)
        entry = e.function("remove_first_byte_of_each_record", [source, destination], fold)
        e.requests.append(dict(op="set_entry", entry=entry))
        cases = (
            ('a"b\nc"\nd\n"e\nf"', 3, '"b\nc"\n\ne\nf"'),
            ('"x""y\nz"\r\n', 1, 'x""y\nz"\r\n'),
            ("ab\n!bad\n", 65, "old"),
            ("ab\n?bad\n", 65, "old"),
            ('ab\n"123\n4567"', 65, "old"),
        )
        for data, code, output in cases:
            e.node("requirement", statement="Only checked LF offsets can close a bounded record",
                   retained=True, targets=[entry], inputs=["input", "output"], exit_code=code,
                   files=dict(setup=dict(input=data, output="old"),
                              expect=dict(input=data, output=output)))
        e.commit(self.binary, self.project)
        self.assertEqual(len(self.success("verify", strict=True)["checks"]), len(cases))
        bad_boundary = dict(boundary, offset=quote)
        self.refuse("invalid_line_boundary", revision=1, edits=[dict(
            op="replace", id=fold, node=dict(operation, line=dict(operation["line"], boundary=bad_boundary)))])

    def test_line_splice_preserves_the_other_bytes_and_checks_the_whole_output(self):
        e = GraphEdits()
        source = e.node("parameter", name="source", ty="path")
        destination = e.node("parameter", name="destination", ty="path")
        state, = e.parameters(["state"])
        line = e.node("parameter", name="line", ty="byte_view")

        def first_byte():
            return e.node("view_byte", view=e.read(line), index=e.node("size", value=0))

        keep = e.binary("less_than", first_byte(), e.integer(ord("x")))
        splice = e.binary("equal", first_byte(), e.integer(ord("a")))
        start, end = [e.node("size", value=index) for index in (2, 4)]
        plan = dict(path=e.read(destination), max_bytes=14, keep_line=keep,
                    line_splice=dict(range=dict(start=start, end=end),
                                     replacement=[0, 92], when=splice))
        operation = dict(kind="fold_file", path=e.read(source), initial=e.integer(0), state=state,
                         line=dict(binding=line, max_bytes=12), update=e.read(state),
                         max_buffer_bytes=4, output=plan)
        fold = e.node(**operation)
        body = e.node("block", statements=[e.node("discard", value=fold)])
        entry = e.node("function", name="replace_selected", params=[source, destination],
                       returns="i32", body=body, result=e.integer(0))
        e.requests.append(dict(op="set_entry", entry=entry))
        cases = (
            (b"a1XXZ\r\nb\nx\na2YY", 0, b"a1\0\\Z\r\nb\na2\0\\"),
            (b"x\nb\n", 0, b"b\n"),
            (b"a1XXZ\nab\n", 65, b"old"),
            (b"a1XXZ\na2YYZ\na3ZZ", 65, b"old"),
        )
        for original, code, selected in cases:
            e.node("requirement", statement="Replace exactly the selected range before commit",
                   targets=[entry], retained=True, inputs=["input", "output"], exit_code=code,
                   files=dict(setup=dict(input=list(original), output="old"),
                              expect=dict(input=list(original), output=list(selected))))
        e.commit(self.binary, self.project)
        self.assertEqual(len(self.success("verify", strict=True)["checks"]), len(cases))
        self.refuse("type_mismatch", revision=1, edits=[
            dict(op="replace", id=splice, node=dict(self.snapshot()[str(splice)], op="add"))])
        too_long = dict(plan, line_splice=dict(plan["line_splice"], replacement=[0] * 4097))
        self.refuse("invalid_line_splice", revision=1, edits=[
            dict(op="replace", id=fold, node=dict(operation, output=too_long))])

    def test_inline_array_reads_and_writes_are_total_inside_a_file_update(self):
        e = GraphEdits()
        state, octet = e.parameters(["state", "byte"])
        init = e.integer(0)
        scratch = e.node("array", name="scratch", inline=True, ty="i32", repeat=2, elements=[init])
        status = e.node("let", name="stored", ty="bool", value=e.node("bool", value=False))
        write = e.node("store_element", array=scratch, index=e.read(octet), value=e.integer(5), status=status)
        value = e.node("load_element", array=scratch, index=e.read(octet), otherwise=e.integer(7))
        total = e.node("let", name="total", ty="i32", value=e.binary("add", e.read(state), value))
        penalty = e.node("set", binding=total, value=e.binary("add", e.read(total), e.integer(1)))
        check = e.node("if", condition=e.read(status), then_block=e.node("block", statements=[]),
                       else_block=e.node("block", statements=[penalty]))
        step = e.node("function", name="add_at", params=[state, octet], returns="i32",
                      body=e.node("block", statements=[scratch, status, write, total, check]),
                      result=e.read(total))
        path = e.node("parameter", name="path", ty="path")
        current, byte = e.parameters(["current", "byte"])
        update = e.node("call", function=step, args=[e.read(current), e.read(byte)])
        scan = e.node("fold_file", path=e.read(path), initial=e.integer(0), state=current,
                      byte=byte, update=update, max_buffer_bytes=4)
        entry = e.function("entry", [path], scan)
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", targets=[entry], retained=True, inputs=["input"], exit_code=26,
               statement="Use the fallback and write status for out-of-range indices",
               files=dict(setup=dict(input=[0,1,2,255])))
        e.commit(self.binary, self.project)
        self.assertEqual(len(self.success("verify", strict=True)["checks"]), 1)
        nodes = self.snapshot()
        self.refuse("inline_array_limit", revision=1, edits=[
            dict(op="replace", id=scratch, node=dict(nodes[str(scratch)], repeat=1025))])
        invalid_store = dict(nodes[str(write)])
        del invalid_store["status"]
        self.refuse("invalid_fold_update", revision=1, edits=[
            dict(op="replace", id=write, node=invalid_store)])

    def test_line_rejection_exposes_state_without_committing_the_result(self):
        e = GraphEdits()
        source = e.node("parameter", name="source", ty="path")
        destination = e.node("parameter", name="destination", ty="path")
        line = e.node("parameter", name="line", ty="byte_view")
        state, = e.parameters(["state"])
        status = e.node("let", name="status", ty="i32", value=e.integer(0))
        rejected = e.node("let", name="rejected", ty="i32", value=e.integer(-1))
        update = e.binary("add", e.read(state), e.integer(1))
        output = dict(path=e.read(destination), max_bytes=8, keep_line=e.node("bool", value=True),
                      reject_when=e.binary("equal", e.read(state), e.integer(2)),
                      accept=e.binary("less_than", e.integer(0), e.read(state)),
                      rejected_state=rejected)
        operation = dict(kind="fold_file", path=e.read(source), initial=e.integer(0), state=state,
                         line=dict(binding=line, max_bytes=4), update=update, status=status,
                         max_buffer_bytes=4, output=output)
        fold = e.node(**operation)
        result = e.node("let", name="result", ty="i32", value=fold)
        report = e.node("byte_buffer", name="report")
        append = e.node("append_json_line", buffer=report, fields=[
            dict(name="result", value=e.read(result)), dict(name="rejected", value=e.read(rejected)),
        ])
        write = e.node("write_stream", buffer=report, stream="stdout")
        entry = e.node("function", name="diagnose", params=[source, destination], returns="i32",
                       body=e.node("block", statements=[status, rejected, result, report, append, write]),
                       result=e.read(status))
        e.requests.append(dict(op="set_entry", entry=entry))
        for data, code, count, failure in (
            ("a\n", 0, 1, -1),
            ("a\nb\n", 65, 0, 2),
            ("", 65, 0, 0),
            ("a\nbcdef", 65, 0, -1),
        ):
            expected = data if code == 0 else "old"
            e.node("requirement", statement="Observe only a rejected policy state", targets=[entry],
                   retained=True, inputs=["input", "output"], exit_code=code,
                   streams=dict(stdout=f'{{"result":{count},"rejected":{failure}}}\n', stderr=""),
                   files=dict(setup=dict(input=data, output="old"),
                              expect=dict(input=data, output=expected)))
        e.commit(self.binary, self.project)
        self.assertEqual(len(self.success("verify", strict=True)["checks"]), 4)
        self.refuse("invalid_rejected_line_state", revision=1, edits=[dict(
            op="replace", id=fold, node=dict(operation, output=dict(output, rejected_state=status)))])

    def test_two_buffer_bounds_produce_the_same_order_sensitive_result(self):
        self.seed()
        baseline = self.snapshot()
        symbol = "checksum"
        self.success("build", output=symbol)
        cases = (b"", b"x", bytes([0, 255]), b"abc", b"1234", bytes(range(256)))
        for data in cases:
            self.native(symbol, data, 0, crc32(data))
        self.native(symbol, None, 74)
        fold = baseline[str(self.fold)]
        self.refuse("invalid_fold_buffer_limit", revision=1, edits=[
            dict(op="replace", id=self.fold, node=dict(fold, max_buffer_bytes=0)),
        ])
        self.success("apply", revision=1, edits=[
            dict(op="replace", id=self.fold, node=dict(fold, max_buffer_bytes=4096)),
        ])
        self.assertEqual(self.snapshot(), baseline | {str(self.fold): dict(fold, max_buffer_bytes=4096)})
        self.success("build", output="large_buffer")
        for data in cases:
            self.native("large_buffer", data, 0, crc32(data))

    def test_fold_without_other_buffer_operations_links_and_counts_as_a_read(self):
        e = GraphEdits()
        path = e.node("parameter", name="file", ty="path")
        state, byte = e.parameters(["state", "byte"])
        update = e.binary("add", e.read(state), e.read(byte))
        fold = e.node("fold_file", path=e.read(path), initial=e.integer(1),
                      state=state, byte=byte, update=update, max_buffer_bytes=1)
        entry = e.function("checksum", [path], fold)
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", statement="Test a fold with no other runtime buffer",
               targets=[entry], inputs=["input"], exit_code=7, files=dict(setup=dict(input=[2, 4])))
        e.commit(self.binary, self.project)
        self.refuse("file_effect_not_allowed", revision=1, edits=[dict(op="insert", node=dict(
            kind="requirement", statement="File reads are disallowed", retained=True,
            targets=[entry], allowed_file_effects=[],
        ))])
        self.success("deliver", revision=1, output="small", edits=[])
        data = self.folder / "data"
        data.write_bytes(bytes([2, 4]))
        result = run([self.folder / "small", data], timeout=5)
        self.assertEqual(result.returncode, 7)

    def test_early_fold_stops_on_updated_state_and_charges_read_ahead(self):
        e = GraphEdits()
        first = e.node("parameter", name="first", ty="path")
        second = e.node("parameter", name="second", ty="path")
        state, byte = e.parameters(["state", "byte"])
        counted = e.binary("add", e.read(state), e.read(byte))
        after_byte = e.read(state)
        threshold = e.integer(6)
        until = e.binary("equal", after_byte, threshold)
        prefix = e.node("fold_file", path=e.read(first), initial=e.integer(5),
                        state=state, byte=byte, update=counted, until=until, max_buffer_bytes=2)
        state2, byte2 = e.parameters(["state", "byte"])
        sum_tail = e.binary("add", e.read(state2), e.read(byte2))
        tail = e.node("fold_file", path=e.read(second), initial=prefix,
                      state=state2, byte=byte2, update=sum_tail, max_buffer_bytes=2)
        entry = e.function("fold_prefix_and_tail", [first, second], tail)
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", statement="Share a read budget across the two paths",
               retained=True, targets=[entry],
               file_read_limits=[dict(max_bytes=4, scope="per_invocation")])
        for first_bytes, second_bytes, exit_code in (
            ([1, 2, 3, 4], [2, 3], 11),
            ([1, 2, 3, 4], [2, 3, 4], 65),
            ([], [2, 3], 10),
        ):
            e.node("requirement", statement="Observe the state and physical reading bound",
                   retained=True, targets=[entry], inputs=["first", "second"], exit_code=exit_code,
                   files=dict(setup=dict(first=first_bytes, second=second_bytes)))
        e.commit(self.binary, self.project)
        self.refuse("binding_out_of_scope", revision=1, edits=[dict(
            op="replace", id=after_byte, node=dict(kind="read", binding=byte))])
        invalid = GraphEdits(1, e.next_id)
        buffer = invalid.node("byte_buffer", name="buffer")
        write = invalid.node("write_stream", buffer=buffer, stream="stdout")
        predicate = invalid.node("function", name="accidental_effect", params=[],
                                 body=invalid.node("block", statements=[buffer, write]),
                                 returns="bool", result=invalid.node("bool", value=True))
        self.refuse("invalid_fold_stop", revision=1, edits=[*invalid.requests[1:], dict(
            op="replace", id=until, node=dict(kind="call", function=predicate, args=[])),
            dict(op="remove", id=after_byte), dict(op="remove", id=threshold)])
        result = self.success("deliver", revision=1, output="bounded-prefix",
                              edits=[], fold_parallel_lanes=2)
        self.assertEqual(len(result["verified_requirements"]), 3)
        self.assertEqual(result["fold_parallel"]["skipped"]["early_stop_requires_order"], 1)

    def test_fold_charges_the_existing_budget_before_later_output(self):
        self.seed(twice=True)
        def example(statement, content, status, expected):
            return dict(kind="requirement", statement=statement, retained=True, targets=[self.entry],
                        inputs=["input", "output"], exit_code=status,
                        files=dict(setup=dict(input=content, output="untouched"),
                                   expect=dict(input=content, output=expected)))

        content = b"abc"
        observed = crc32(content + content)
        value = observed if observed < 2**31 else observed - 2**32
        requirements = [
            dict(kind="requirement", statement="Share seven read bytes across folds", retained=True,
                 targets=[self.entry], file_read_limits=[dict(max_bytes=7, scope="per_invocation")]),
            dict(kind="requirement", statement="Read input and write output", retained=True, targets=[self.entry],
                 allowed_file_effects=[dict(effect="read", argument=0), dict(effect="write", argument=1)]),
            example("Pass when both folds fit", "abc", 0, str(value)),
            example("Fail before touching output", "abcd", 65, "untouched"),
        ]
        result = self.success("deliver", revision=1, output="limited", edits=[
            dict(op="insert", node=requirement) for requirement in requirements
        ])
        self.assertEqual(result["artifact"]["status"], "published")
        self.assertEqual(len(result["verified_requirements"]), 2)
        self.native("limited", content, 0, observed)
        self.native("limited", b"abcd", 65)

    def test_fold_accepts_a_large_explicit_limit_and_respects_the_shared_total(self):
        self.seed(buffers=[64 * 1024, 64 * 1024])
        default_limit = 8 * 1024 * 1024
        allowed_size = default_limit + 1
        one_too_large = b"a" * (allowed_size + 1)
        allowed = one_too_large[:-1]
        self.success("build", output="implicit")
        self.native("implicit", allowed, 65)
        edits = [dict(op="insert", node=dict(
            kind="requirement", statement="Set the streaming and shared budgets",
            retained=True, targets=[self.entry],
            file_read_limits=[
                dict(parameter=self.input, max_bytes=allowed_size + 1),
                dict(scope="per_invocation", max_bytes=2 * allowed_size),
            ],
        ))]
        self.success("apply", revision=1, edits=edits)
        self.success("build", output="large")
        self.native("large", allowed, 0, crc32(allowed, crc32(allowed)))
        self.native("large", one_too_large, 65)
        self.native("large", one_too_large + b"z", 65)

    def test_host_profile_pins_the_fold_buffer_and_publishes_the_reviewed_artifact(self):
        self.seed()
        self.success("apply", revision=1, edits=[dict(op="insert", node=dict(
            kind="requirement", statement="Keep the result for empty files", retained=True,
            targets=[self.entry], inputs=["input", "output"], exit_code=0,
            files=dict(setup=dict(input=""), expect=dict(output="0")),
        ))])
        before = self.project.read_bytes()
        git(self.folder, "init", "--quiet")
        git(self.folder, "add", "--", self.project.name)
        git(self.folder, "commit", "--quiet", "-m", "Approve the checksum behavior")
        baseline = git(self.folder, "rev-parse", "HEAD").stdout.strip()
        configuration = self.folder / "release.json"
        request = dict(revision=2, edits=[], output="deployment")

        def configure(cap, artifact="executable"):
            fields = dict(format=1, artifact=artifact, preserve_from=baseline, max_fold_buffer_bytes=cap)
            configuration.write_text(json.dumps(fields), encoding="utf-8")

        def reject(code, **extra):
            response, result = self.request("deliver", **request, **extra)
            self.assertTrue(response["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], code, result)
            self.assertEqual(self.project.read_bytes(), before)
            self.assertFalse((self.folder / "deployment").exists())

        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(configuration)}):
            configure(0)
            reject("invalid_release_policy", dry_run=True)
            configure(1, "dylib")
            reject("invalid_release_policy", dry_run=True)
            configure(3)
            whole = self.success("deliver", **request, dry_run=True)
            configure(1)
            reject("release_preflight_changed", expected_preflight_sha256=whole["preflight_sha256"])
            reject("release_policy_conflict", dry_run=True, max_fold_buffer_bytes=3)
            bounded = self.success("deliver", **request, dry_run=True)
            self.assertNotEqual(whole["artifact"]["sha256"], bounded["artifact"]["sha256"])
            self.assertEqual(len(bounded["verified_requirements"]), 1)
            published = self.success("deliver", **request, expected_preflight_sha256=bounded["preflight_sha256"])
            self.assertEqual(published["artifact"]["status"], "published")
            self.assertEqual(published["artifact"]["sha256"], bounded["artifact"]["sha256"])
            self.assertEqual(published["max_fold_buffer_bytes"], 1)
            self.assertEqual(self.project.read_bytes(), before)
            fold = self.snapshot()[str(self.fold)]
            affected = self.success("deliver", revision=2, output="next_deployment", dry_run=True, edits=[
                dict(op="replace", id=self.fold, node=dict(fold, max_buffer_bytes=4)),
            ])
            self.assertEqual(affected["preservation"]["checks"]["old_examples"]["passed"], 1, affected)
        self.assertEqual(self.project.read_bytes(), before)
        self.native("deployment", b"123456789", 0, crc32(b"123456789"))

    def test_update_scope_rejects_recursion_captures_and_forbidden_calls(self):
        self.seed()
        nodes = self.snapshot()
        e = GraphEdits(1, self.next_id)
        recursion = [e.read(param) for param in nodes[str(self.step)]["params"]]
        replace = dict(op="replace", id=nodes[str(self.step)]["result"],
                       node=dict(kind="call", function=self.step, args=recursion))
        self.refuse("invalid_fold_update", revision=1, edits=[*e.requests[1:], replace])
        e = GraphEdits(1, self.next_id)
        body = nodes[str(self.step)]["body"]
        loop = e.node("while", condition=e.node("bool", value=True), body=e.node("block", statements=[]))
        self.refuse("invalid_fold_update", revision=1, edits=[*e.requests[1:],
            dict(op="replace", id=body, node=dict(kind="block", statements=[*nodes[str(body)]["statements"], loop])),
        ])
        argument = nodes[str(self.update)]["args"][0]
        self.refuse("binding_out_of_scope", revision=1, edits=[
            dict(op="replace", id=argument, node=dict(kind="read", binding=self.input)),
        ])
        self.refuse("forbidden_call", revision=1, edits=[dict(op="insert", node=dict(
            kind="requirement", statement="Do not call the update", retained=True, targets=[self.step],
            forbid_calls=dict(modules=[self.module]),
        ))])

    def test_reduction_implementations_are_validated_as_one_edit(self):
        scope = seed_bundle(self.binary, self.project)
        reducers = scope["reducers"]
        edit = dict(op="implement_file_reductions", function=scope["analyse"],
                    reducers=reducers, max_buffer_bytes=3)
        for code, changes in (
            ("invalid_file_reducer_field", dict(reducers=[*reducers, reducers[0]])),
            ("invalid_file_reducer_field", dict(reducers=[dict(reducers[0], field=scope["record"]), reducers[1]])),
            ("missing_file_reducer", dict(reducers=reducers[:1])),
            ("invalid_file_reducer_type", dict(reducers=[dict(reducers[0], initial=True), reducers[1]])),
            ("invalid_file_reducer_type", dict(reducers=[dict(reducers[0], update=scope["analyse"]), reducers[1]])),
            ("invalid_fold_buffer_limit", dict(max_buffer_bytes=0)),
            ("invalid_file_reduction_target", dict(function=scope["entry"])),
        ):
            self.refuse(code, revision=1, edits=[edit | changes])
        nodes = self.snapshot()
        e = GraphEdits(1, scope["next_id"])
        step = nodes[str(reducers[1]["update"])]
        loop = e.node("while", condition=e.node("bool", value=True), body=e.node("block", statements=[]))
        invalid = dict(op="replace", id=step["body"], node=dict(kind="block", statements=[loop]))
        self.refuse("invalid_fold_update", revision=1, edits=[*e.requests[1:], invalid, edit])
        response = self.success("apply", revision=1, verify=True,
                                edits=[dict(edit, reducers=list(reversed(reducers)))])
        self.assertEqual(response["refactorings"][0]["implemented_file_reductions"], dict(
            function=scope["analyse"], fold=scope["initial_result"], fields=2))
        self.assertEqual(self.snapshot()[str(scope["initial_result"])]["kind"], "fold_file")
        self.refuse("invalid_file_reduction_target", revision=2, edits=[edit])

    def test_constructs_a_coupled_scan_and_validates_its_initial_record(self):
        e = GraphEdits()
        total, previous = [e.node("record_field", name=name, ty="i32")
                           for name in ("total", "previous")]
        fields = [total, previous]
        record = e.node("record_type", name="Totals", fields=fields)
        state = {"record":record}
        prior = e.node("parameter", name="state", ty=state)
        octet, = e.parameters(("byte",))
        added = e.binary("add", get(e, prior, total), e.read(octet))
        update = function(e, "step", [prior, octet],
                          record_value(e, record, fields, (added, get(e, prior, total))), state)
        path = e.node("parameter", name="path", ty="path")
        hole = e.node("hole", ty=state)
        scan = function(e, "scan", [path], hole, state)
        constants = record_value(e, record, fields, (e.integer(6), e.integer(1)))
        initial_function = function(e, "initial", [], constants, state)
        input_ = e.node("parameter", name="input", ty="path")
        report = e.node("call", function=scan, args=[e.read(input_)])
        entry = function(e, "report", [input_], e.node("record_get", value=report, field=previous), "i32")
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", statement="Return the total before the final octet", retained=True,
               targets=[entry], inputs=["input"], exit_code=16, files=dict(setup=dict(input=[4, 6, 1])))
        e.commit(self.binary, self.project)

        initial = dict(record=record, fields={str(total):6, str(previous):1})
        apply = dict(op="implement_file_fold", function=scan, initial=initial, update=update, max_buffer_bytes=1)
        incomplete = dict(record=record, fields={str(total):6})
        self.refuse("invalid_file_fold_initial", revision=1, edits=[dict(apply, initial=incomplete)])
        self.refuse("invalid_file_fold_update", revision=1, edits=[dict(apply, update=entry)])
        self.refuse("invalid_file_fold_initial", revision=1,
                    edits=[dict(apply, initial={"function":scan})])
        self.success("deliver", revision=1, output="direct", dry_run=True, edits=[apply])
        self.assertEqual(self.snapshot()[str(hole)]["kind"], "hole")
        built = self.success("deliver", revision=1, output="coupled",
                             edits=[dict(apply, initial={"function":initial_function})])
        self.assertEqual(built["artifact"]["status"], "published")
        self.assertEqual(built["refactorings"], [dict(
            edit=0, implemented_file_fold=dict(function=scan, fold=hole, fields=2))])
        nodes = self.snapshot()
        fold = nodes[str(hole)]
        self.assertEqual(fold["kind"], "fold_file")
        self.assertEqual(nodes[str(fold["initial"])], dict(kind="call", function=initial_function, args=[]))

    def test_record_reducers_keep_boolean_and_size_state_across_chunks(self):
        e = GraphEdits()
        bit, byte = e.node("parameter", name="bit", ty="bool"), e.parameters(["byte"])[0]
        seen = e.binary("or", e.read(bit), e.binary("equal", e.read(byte), e.integer(255)))
        scan = e.node("function", name="has_marker", params=[bit, byte], returns="bool",
                      body=e.node("block", statements=[]), result=seen)
        size, byte = e.node("parameter", name="size", ty="size"), e.parameters(["byte"])[0]
        plus = e.binary("size_add", e.read(size), e.node("size", value=1))
        count = e.node("function", name="count_bytes", params=[size, byte], returns="size",
                       body=e.node("block", statements=[]), result=plus)
        fields = [e.node("record_field", name="marker", ty="bool"),
                  e.node("record_field", name="count", ty="size")]
        record = e.node("record_type", name="Mixed", fields=fields)
        path = e.node("parameter", name="path", ty="path")
        analyse = e.node("function", name="analyse", params=[path], returns={"record":record},
                         body=e.node("block", statements=[]), result=e.node("hole", ty={"record":record}))
        input_ = e.node("parameter", name="input", ty="path")
        report = e.node("let", name="report", ty={"record":record},
                        value=e.node("call", function=analyse, args=[e.read(input_)]))
        flag = e.node("record_get", value=e.read(report), field=fields[0])
        count32 = e.node("size_low_i32", value=e.node("record_get", value=e.read(report), field=fields[1]))
        result = e.node("let", name="result", ty="i32", value=count32)
        marked = e.node("set", binding=result, value=e.binary("add", e.read(result), e.integer(10)))
        adjust = e.node("if", condition=flag, then_block=e.node("block", statements=[marked]),
                        else_block=e.node("block", statements=[]))
        entry = e.node("function", name="observe", params=[input_], returns="i32",
                       body=e.node("block", statements=[report, result, adjust]), result=e.read(result))
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", statement="Pass both scalar fields across two chunks", retained=True,
               targets=[entry], inputs=["input"], exit_code=13, files=dict(setup=dict(input=[255, 1, 2])))
        e.commit(self.binary, self.project)
        self.success("deliver", revision=1, output="mixed", edits=[dict(
            op="implement_file_reductions", function=analyse, max_buffer_bytes=1,
            reducers=[dict(field=fields[0], initial=False, update=scan),
                      dict(field=fields[1], initial={"size":0}, update=count)],
        )])
        input_path = self.folder / "probe"
        for payload, exit_code in ((b"", 0), (b"abc", 3), (b"abc\xff", 14), (b"\xffabc", 14)):
            input_path.write_bytes(payload)
            self.assertEqual(run([self.folder / "mixed", input_path], timeout=5).returncode, exit_code)

    def test_fold_lookup_falls_back_without_a_proof_and_keeps_the_source(self):
        seed_lookup(self.binary, self.project)
        before = self.project.read_bytes()
        request = dict(revision=1, edits=[])
        with patch.dict(os.environ, {"MIZUME_Z3": str(self.folder / "missing-solver")}):
            small = self.success("deliver", **request, output="small", fold_lookup_budget_bytes=1027)
            self.assertEqual(small["fold_lookup"], dict(
                budget_bytes=1027, table_bytes=0, proved_updates=0, specialized_calls=0))
            fallback = self.success("deliver", **request, output="fallback", fold_lookup_budget_bytes=1028)
            self.assertEqual(fallback["fold_lookup"]["skipped"], {"solver_unavailable":1}, fallback)
            self.assertEqual(fallback["artifact"]["status"], "published")
            self.assertEqual((self.folder / "fallback").read_bytes(), (self.folder / "small").read_bytes())
        self.assertEqual(before, self.project.read_bytes())

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_fold_lookup_proves_only_octet_calls_and_reuses_the_reviewed_artifact(self):
        self.seed()
        initial = self.snapshot()
        e = GraphEdits(1, self.next_id)
        body = initial[str(self.entry)]["body"]
        statements = initial[str(body)]["statements"]
        buffer = statements[0]
        line = e.node("append_byte", buffer=buffer, value=e.integer(10))
        state, byte = 5, 65536
        octet = e.node("call", function=self.step, args=[e.integer(state), e.integer(byte)])
        append = e.node("append_i32", buffer=buffer, value=octet)
        # This direct call is outside the 0..255 domain of the fold body.
        expected_direct = state ^ byte
        for _ in range(8):
            expected_direct = (expected_direct >> 1) ^ (POLYNOMIAL & 0xffffffff if expected_direct & 1 else 0)
        expected_direct = expected_direct if expected_direct < 2**31 else expected_direct - 2**32
        e.node("requirement", statement="Keep the full-width helper behavior outside the fold", retained=True,
               targets=[self.entry], inputs=["input", "output"], exit_code=0,
               files=dict(setup=dict(input="abc"), expect=dict(output=f"{crc32(b'abc')}\n{expected_direct}")))
        e.requests.append(dict(op="replace", id=body,
                               node=dict(kind="block", statements=[*statements[:-1], line, append, statements[-1]])))
        e.commit(self.binary, self.project)
        before = self.project.read_bytes()
        git(self.folder, "init", "--quiet")
        git(self.folder, "add", "--", self.project.name)
        git(self.folder, "commit", "--quiet", "-m", "Approve full-width behavior and a file result")
        base = git(self.folder, "rev-parse", "HEAD").stdout.strip()
        policy = self.folder / "release.json"
        request = dict(revision=2, output="lookup", edits=[])

        def configure(budget):
            policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=base,
                                             fold_lookup_budget_bytes=budget)), encoding="utf-8")

        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
            configure(0)
            disabled = self.success("deliver", **request, dry_run=True)
            configure(1028)
            response, stale = self.request("deliver", **request, expected_preflight_sha256=disabled["preflight_sha256"])
            self.assertTrue(response["isError"], stale)
            self.assertEqual(stale["diagnostics"][0]["code"], "release_preflight_changed", stale)
            planned = self.success("deliver", **request, dry_run=True)
            self.assertEqual(planned["fold_lookup"], dict(
                budget_bytes=1028, table_bytes=1028, proved_updates=1, specialized_calls=1))
            self.assertNotEqual(disabled["artifact"]["sha256"], planned["artifact"]["sha256"])
            published = self.success("deliver", **request, expected_preflight_sha256=planned["preflight_sha256"])
            self.assertEqual(published["artifact"]["sha256"], planned["artifact"]["sha256"])
            self.assertEqual(published["verified_requirements"], planned["verified_requirements"])
            fold = self.snapshot()[str(self.fold)]
            affected = self.success("deliver", **dict(request, output="next", edits=[
                dict(op="replace", id=self.fold, node=dict(fold, max_buffer_bytes=1))]), dry_run=True)
            self.assertEqual(affected["preservation"]["checks"]["old_examples"]["passed"], 1, affected)
            self.assertEqual(affected["fold_lookup"]["specialized_calls"], 1)
        self.assertEqual(before, self.project.read_bytes())
        incoming, outgoing = self.folder / "native-in", self.folder / "native-out"
        contents = bytes(range(256)) * 2
        incoming.write_bytes(contents)
        result = run([self.folder / "lookup", incoming, outgoing], capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result)
        checksum, direct = map(int, outgoing.read_text().splitlines())
        self.assertEqual((checksum & 0xffffffff, direct), (crc32(contents), expected_direct))

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_non_equivalent_lookup_does_not_replace_a_reducer(self):
        seed_lookup(self.binary, self.project, entry_step="sum_byte")
        release = self.success("deliver", revision=1, edits=[], output="sum", fold_lookup_budget_bytes=1028)
        self.assertEqual(release["fold_lookup"]["skipped"], {"different_result":1}, release)
        self.assertEqual(release["fold_lookup"]["table_bytes"], 0)
        incoming, outgoing = self.folder / "native-in", self.folder / "native-out"
        contents = bytes(range(256)) * 2
        incoming.write_bytes(contents)
        result = run([self.folder / "sum", incoming, outgoing], capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(int(outgoing.read_text()), sum(contents))

    def test_parallel_file_profile_requires_valid_lanes_and_a_usable_schedule(self):
        seed_lookup(self.binary, self.project, buffer_bytes=1024 * 1024)
        before = self.project.read_bytes()
        request = dict(revision=1, edits=[], dry_run=True, output="parallel")
        for invalid in (0, 5):
            response, details = self.request("deliver", **request, fold_parallel_lanes=invalid)
            self.assertTrue(response["isError"], details)
            self.assertEqual(details["diagnostics"][0]["code"], "invalid_arguments")
        response, details = self.request("deliver", **request, artifact="dylib", fold_parallel_lanes=2)
        self.assertTrue(response["isError"], details)
        self.assertEqual(details["diagnostics"][0]["code"], "invalid_arguments")
        small = self.success("deliver", **request, max_fold_buffer_bytes=32768, fold_parallel_lanes=4)
        self.assertEqual(small["fold_parallel"]["skipped"], {"input_buffer_too_small":1}, small)
        with patch.dict(os.environ, {"MIZUME_Z3": str(self.folder / "missing-solver")}):
            unresolved = self.success("deliver", **request, fold_parallel_lanes=4)
            self.assertEqual(unresolved["fold_parallel"]["skipped"], {"solver_unavailable":1}, unresolved)
            self.assertEqual(unresolved["fold_parallel"]["linear_folds"], 0)
        self.assertEqual(self.project.read_bytes(), before)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_parallel_addition_joins_chunks_with_a_nonzero_seed(self):
        initial = 2**31 - 5
        seed_lookup(self.binary, self.project, entry_step="sum_byte", buffer_bytes=1024 * 1024, initial=initial)
        before = self.project.read_bytes()
        release = self.success("deliver", revision=1, edits=[], output="sum", fold_parallel_lanes=4)
        self.assertEqual(release["fold_parallel"], dict(max_lanes=4, additive_folds=1, linear_folds=0))
        incoming, outgoing = self.folder / "native-in", self.folder / "native-out"
        for contents in (b"", b"x", b"\xff" * (512 * 1024 + 1), bytes(range(256)) * (1024 * 5)):
            incoming.write_bytes(contents)
            result = run([self.folder / "sum", incoming, outgoing], capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result)
            self.assertEqual(int(outgoing.read_text()) & 0xffffffff, (initial + sum(contents)) & 0xffffffff)
        self.assertEqual(before, self.project.read_bytes())

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_parallel_join_rejects_a_nonlinear_table_after_step_equivalence(self):
        seed_lookup(self.binary, self.project, entry_step="nonlinear", buffer_bytes=1024 * 1024)
        release = self.success("deliver", revision=1, edits=[], output="serial",
                               fold_lookup_budget_bytes=1028, fold_parallel_lanes=4)
        self.assertEqual(release["fold_lookup"]["proved_updates"], 1)
        self.assertEqual(release["fold_parallel"]["linear_folds"], 0)
        self.assertEqual(release["fold_parallel"]["skipped"], {"nonlinear_transition":1})
        incoming, outgoing = self.folder / "native-in", self.folder / "native-out"
        contents = bytes([255 ^ 113])
        incoming.write_bytes(contents)
        result = run([self.folder / "serial", incoming, outgoing], capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(int(outgoing.read_text()) & 0xffffffff, crc32c(0, contents) ^ 1)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_affine_parallel_join_uses_the_original_nonlinear_step_on_fallback(self):
        delta = AFFINE_MULTIPLIER_DELTA
        state = AFFINE_WITNESS_STATE
        seed_variable(self.binary, self.project, delta=delta, nonlinear=True, initial=state)
        before = self.project.read_bytes()
        released = self.success("deliver", revision=1, edits=[], output="unmodified", fold_parallel_lanes=4)
        profile = released["fold_parallel"]
        self.assertEqual(profile.get("affine_folds", 0), 0, profile)
        self.assertEqual(profile["linear_folds"], 0)
        self.assertEqual(profile["additive_folds"], 0)
        self.assertEqual(sum(profile["skipped"].values()), 1)
        self.assertEqual(self.project.read_bytes(), before)
        incoming, outgoing = self.folder / "native-in", self.folder / "native-out"
        contents = bytes([AFFINE_WITNESS_BYTE]) + b"\xff" * (512 * 1024)
        incoming.write_bytes(contents)
        expected = variable_fingerprint(state, contents, delta, nonlinear=True)
        self.assertNotEqual(expected, variable_fingerprint(state, contents, delta))
        run_result = run([self.folder / "unmodified", incoming, outgoing], capture_output=True, timeout=5)
        self.assertEqual(run_result.returncode, 0, run_result)
        self.assertEqual(int(outgoing.read_text()) & 0xffffffff, expected)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_record_parallel_join_requires_each_reducer_to_read_its_own_state(self):
        scope = seed_bundle(self.binary, self.project, variable=True)
        operation = dict(op="implement_file_reductions", function=scope["analyse"],
                         reducers=scope["reducers"], max_buffer_bytes=1024 * 1024)
        built = self.success("deliver", revision=1, edits=[operation], output="independent",
                             fold_parallel_lanes=4, fold_lookup_budget_bytes=1028)
        self.assertEqual(built["fold_parallel"]["record_folds"], 1, built)
        self.assertEqual(built["fold_lookup"]["proved_updates"], 1, built)
        nodes = self.snapshot()
        fold = nodes[str(scope["initial_result"])]
        update = nodes[str(fold["update"])]
        values = {item["field"]:item["value"] for item in update["fields"]}
        fingerprint_call = nodes[str(values[scope["reducers"][2]["field"]])]
        old_state_read = fingerprint_call["args"][0]
        field_read = nodes[str(old_state_read)]
        cross = dict(op="replace", id=old_state_read, node=dict(field_read, field=scope["reducers"][1]["field"]))
        revised = self.success("deliver", revision=2, edits=[cross], output="dependent",
                               fold_parallel_lanes=4, fold_lookup_budget_bytes=1028)
        self.assertEqual(revised["fold_parallel"]["skipped"], {"unsupported_update_shape":1}, revised)
        self.assertNotIn("record_folds", revised["fold_parallel"])
        incoming, outgoing = self.folder / "native-in", self.folder / "native-out"
        contents = bytes(range(256)) * 2049
        incoming.write_bytes(contents)
        for name, fingerprint in (
            ("independent", variable_fingerprint(AFFINE_INITIAL, contents, AFFINE_MULTIPLIER_DELTA)),
            ("dependent", variable_fingerprint(sum(contents[:-1]), contents[-1:], AFFINE_MULTIPLIER_DELTA)),
        ):
            result = run([self.folder / name, incoming, outgoing], capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result)
            numbers = tuple(int(value) & 0xffffffff for value in outgoing.read_text().splitlines())
            self.assertEqual(numbers, (crc32(contents), sum(contents), fingerprint))

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_coupled_state_joins_in_record_order_and_refuses_a_nonlinear_variant(self):
        initial = (COUPLED_WITNESS_STATE, 23)
        contents = bytes([COUPLED_WITNESS_BYTE]) + bytes(range(256)) * 2051
        for nonlinear in (False, True):
            with self.subTest(nonlinear=nonlinear):
                filename = "nonlinear" if nonlinear else "affine"
                self.project = self.folder / (filename + ".spg.json")
                seed_coupled(self.binary, self.project, nonlinear=nonlinear, initial_values=initial)
                source = self.project.read_bytes()
                result = self.success("deliver", revision=1, output=filename, edits=[], fold_parallel_lanes=4)
                profile = result["fold_parallel"]
                self.assertEqual(profile.get("coupled_folds", 0), int(not nonlinear), profile)
                if nonlinear:
                    self.assertEqual(profile["skipped"], {"nonlinear_transition":1})
                incoming, outgoing = self.folder / "native-in", self.folder / "native-out"
                incoming.write_bytes(contents)
                executed = run([self.folder / filename, incoming, outgoing], capture_output=True, timeout=5)
                self.assertEqual(executed.returncode, 0, executed)
                numbers = tuple(int(value) & 0xffffffff for value in outgoing.read_text().splitlines())
                self.assertEqual(numbers, coupled_totals(initial, contents, nonlinear=nonlinear))
                self.assertEqual(self.project.read_bytes(), source)
        self.assertNotEqual(coupled_totals(initial, contents), coupled_totals(initial, contents, nonlinear=True))

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_finite_join_preserves_open_quotes_and_rejects_counter_dependent_state(self):
        incoming, outgoing = self.folder / "native-in", self.folder / "native-out"
        for nonlinear in (False, True):
            with self.subTest(nonlinear=nonlinear):
                name = "dependent" if nonlinear else "csv"
                self.project = self.folder / (name + ".spg.json")
                seed_finite(self.binary, self.project, nonlinear=nonlinear, initial=FINITE_WITNESS_COUNT)
                source = self.project.read_bytes()
                result = self.success("deliver", revision=1, output=name, edits=[], fold_parallel_lanes=4)
                profile = result["fold_parallel"]
                self.assertEqual(profile.get("finite_folds", 0), int(not nonlinear), profile)
                if nonlinear:
                    self.assertEqual(profile["skipped"], {"counter_dependent_transition":1})
                count = 512 * 1024
                contents = bytes([FINITE_WITNESS_BYTE]) + b"\n" * count
                incoming.write_bytes(contents)
                status = run([self.folder / name, incoming, outgoing], capture_output=True, timeout=5)
                self.assertEqual(status.returncode, 0, status)
                expected = (FINITE_WITNESS_COUNT, 1) if nonlinear else (FINITE_WITNESS_COUNT + count, 0)
                self.assertEqual(tuple(map(int, outgoing.read_text().splitlines())), expected)
                if not nonlinear:
                    incoming.write_bytes(b'"' + b"\n" * count)
                    status = run([self.folder / name, incoming, outgoing], capture_output=True, timeout=5)
                    self.assertEqual(status.returncode, 0, status)
                    self.assertEqual(tuple(map(int, outgoing.read_text().splitlines())), (FINITE_WITNESS_COUNT, 1))
                self.assertEqual(self.project.read_bytes(), source)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_finite_join_keeps_both_flags_across_parallel_ranges(self):
        window = 1024 * 1024
        spanning = boundary_case(window // 4)
        spanning += b"2,x," + b"y" * (window - len(spanning) - 6) + b"\r\n"
        contents = b"\n" + b"x" * (window - 3) + b"\r\n"
        for swap_mode_fields in (False, True):
            with self.subTest(swap_mode_fields=swap_mode_fields):
                name = "reordered" if swap_mode_fields else "crlf"
                self.project = self.folder / f"{name}.spg.json"
                seed_crlf(self.binary, self.project, swap_mode_fields=swap_mode_fields)
                result = self.success("deliver", revision=1, output=name, edits=[], fold_parallel_lanes=4)
                profile = result["fold_parallel"]
                self.assertEqual(profile["finite_folds"], 1)
                self.assertEqual(profile["reset_mode_folds"], 1)
                program = self.folder / name
                observe_crlf(program, spanning, (False, True, 0), (2, 0, 0))
                for quoted in (False, True):
                    for previous_cr in (False, True):
                        expected_rows = 37 if quoted else 38 + int(previous_cr)
                        observe_crlf(program, contents, (quoted, previous_cr, 37), (expected_rows, quoted, 0))


if __name__ == "__main__":
    unittest.main()
