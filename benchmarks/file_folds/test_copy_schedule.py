"""Check native file schedules that carry positions across byte segments."""

import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.file_folds.derive_coupled_join import function, get, record_value
from benchmarks.file_folds.derive_finite_join import condition
from benchmarks.support import GraphEdits, call, regression_binary


WINDOW = 1024 * 1024
OFFSET = 2**31 - 4


def seed(binary, graph, *, reset_outside=None):
    edit = GraphEdits()
    fields = [edit.node("record_field", name=name, ty="i32")
              for name in ("tag", "offset", "position")]
    record = edit.node("record_type", name="Position", fields=fields)
    ty = dict(record=record)
    tag, offset, position = fields
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("octet",))
    seen = edit.node("let", name="position", ty="i32", value=get(edit, state, position))
    mode = edit.node("let", name="mode", ty="i32", value=edit.integer(0))
    cr = edit.binary("equal", edit.read(byte), edit.integer(13))
    set_mode = edit.node("set", binding=mode, value=edit.integer(7))
    after_cr = edit.binary("equal", get(edit, state, tag), edit.integer(7))
    lf = edit.binary("equal", edit.read(byte), edit.integer(10))
    mark = edit.binary("and", after_cr, lf)
    index = get(edit, state, offset)
    copy = edit.node("set", binding=seen, value=index)
    next_offset = edit.binary("add", get(edit, state, offset), edit.integer(1))
    if reset_outside is None:
        clear = edit.binary("equal", edit.read(byte), edit.integer(33))
    else:
        first, last = reset_outside
        below = edit.binary("less_than", edit.read(byte), edit.integer(first))
        above = edit.binary("less_than", edit.integer(last), edit.read(byte))
        clear = edit.binary("or", below, above)
    reset = edit.node("set", binding=seen, value=edit.integer(-1))
    update = function(edit, "record_byte", [state, byte], record_value(
        edit, record, fields, (edit.read(mode), next_offset, edit.read(seen))), ty,
        statements=[seen, mode, condition(edit, cr, [set_mode]),
                    condition(edit, clear, [reset]), condition(edit, mark, [copy])])

    data = edit.node("parameter", name="input", ty="path")
    destination = edit.node("parameter", name="output", ty="path")
    seed = record_value(edit, record, fields, (edit.integer(0), edit.integer(OFFSET), edit.integer(-1)))
    initial_function = function(edit, "initial", [], seed, ty)
    initial = edit.node("call", function=initial_function, args=[])
    state = edit.node("parameter", name="progress", ty=ty)
    byte, = edit.parameters(("octet",))
    invocation = edit.node("call", function=update, args=[edit.read(state), edit.read(byte)])
    folded = edit.node("fold_file", path=edit.read(data), initial=initial, state=state, byte=byte,
                       update=invocation, max_buffer_bytes=WINDOW)
    report = edit.node("let", name="report", ty=ty, value=folded)
    output = edit.node("byte_buffer", name="output")
    render = edit.node("append_i32", buffer=output, value=get(edit, report, position))
    save = edit.node("save_bytes", buffer=output, path=edit.read(destination))
    entry = function(edit, "locate", [data, destination], edit.integer(0), "i32",
                     statements=[report, output, render, save])
    edit.requests.append(dict(op="set_entry", entry=entry))
    edit.node("requirement", statement="Read no more than three windows", retained=True, targets=[entry],
              file_read_limits=[dict(parameter=data, max_bytes=3 * WINDOW)])
    edit.node("requirement", statement="Report an absent delimiter", retained=True, targets=[entry],
              inputs=["input", "output"], exit_code=0,
              files=dict(setup=dict(input="abc"), expect=dict(output="-1")))
    edit.commit(binary, graph)
    return index, edit.next_id, fields


class CopyScheduleTests(unittest.TestCase):
    binary = regression_binary()

    def test_local_scan_distinguishes_ordinary_octets_from_pending_continuations(self):
        with TemporaryDirectory() as path:
            root = Path(path).resolve()
            graph = root / "local.spg.json"
            e = GraphEdits()
            fields = [e.node("record_field", name=name, ty="i32")
                      for name in ("mode", "offset", "start", "count")]
            record = e.node("record_type", name="Tokens", fields=fields)
            ty = dict(record=record)
            mode, offset, start, count = fields
            state = e.node("parameter", name="state", ty=ty)
            byte, = e.parameters(("byte",))
            column = e.binary("add", e.binary("multiply", get(e, state, mode), e.integer(256)), e.read(byte))
            rows = (
                [int(n == ord("%")) for n in range(256)],
                [2 if n == ord("A") else 3 for n in range(256)],
                [0 if n == ord("A") else 3 for n in range(256)],
                [3] * 256,
            )
            next_mode = e.node("let", name="next_mode", ty="i32",
                               value=e.node("i32_table", index=column, values=sum(rows, []), default=3))
            last_start = e.node("let", name="last_start", ty="i32", value=get(e, state, start))
            capture = e.node("set", binding=last_start, value=get(e, state, offset))
            previous = e.node("let", name="tokens", ty="i32", value=get(e, state, count))
            add = e.node("set", binding=previous, value=e.binary("add", e.read(previous), e.integer(1)))
            update = function(e, "step", [state, byte], record_value(e, record, fields, [
                e.read(next_mode), e.binary("add", get(e, state, offset), e.integer(1)),
                e.read(last_start), e.read(previous),
            ]), ty, statements=[
                next_mode, last_start, previous,
                condition(e, e.binary("equal", get(e, state, mode), e.integer(0)), [capture]),
                condition(e, e.binary("equal", e.read(next_mode), e.integer(0)), [add]),
            ])

            incoming, outgoing = (e.node("parameter", name=name, ty="path") for name in ("input", "output"))
            initial = record_value(e, record, fields, map(e.integer, (0, 0, -1, 0)))
            accumulator = e.node("parameter", name="state", ty=ty)
            byte, = e.parameters(("byte",))
            fold = e.node("fold_file", path=e.read(incoming), initial=initial, state=accumulator, byte=byte,
                          update=e.node("call", function=update, args=[e.read(accumulator), e.read(byte)]),
                          max_buffer_bytes=WINDOW)
            result = e.node("let", name="result", ty=ty, value=fold)
            text = e.node("byte_buffer", name="text")
            entry = function(e, "scan", [incoming, outgoing], e.integer(0), "i32", statements=[
                result, text, e.node("append_i32", buffer=text, value=get(e, result, count)),
                e.node("append_byte", buffer=text, value=e.integer(10)),
                e.node("append_i32", buffer=text, value=get(e, result, start)),
                e.node("save_bytes", buffer=text, path=e.read(outgoing)),
            ])
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("requirement", statement="Observe one escape between ordinary digits", retained=True,
                   targets=[entry], inputs=["input", "output"], exit_code=0,
                   files=dict(setup=dict(input="A%AAA"), expect=dict(output="3\n4")))
            e.commit(self.binary, graph)

            for workers in (1, 4):
                reply, compiled = call(self.binary, graph, "deliver", dict(
                    revision=1, edits=[], output=f"scan-{workers}", fold_parallel_lanes=workers))
                self.assertFalse(reply["isError"], compiled)
                self.assertEqual(compiled["fold_parallel"]["local_scans"], 1)
                data, output = root / "input", root / "output"
                for boundary in (WINDOW // 4, WINDOW):
                    prefix = b"A" * (boundary - 1)
                    data.write_bytes(prefix + b"%AA" + b"A" * WINDOW)
                    execution = run([compiled["artifact"]["output"], data, output], timeout=10)
                    self.assertEqual(execution.returncode, 0, execution)
                    self.assertEqual(output.read_text(), f"{boundary + WINDOW}\n{boundary + WINDOW + 1}")
                    data.write_bytes(prefix + b"%AA%Ax" + b"A" * WINDOW)
                    execution = run([compiled["artifact"]["output"], data, output], timeout=10)
                    self.assertEqual(execution.returncode, 0, execution)
                    self.assertEqual(output.read_text(), f"{boundary}\n{boundary + 2}")

    def test_infers_modes_and_carries_a_copied_position_without_z3(self):
        with TemporaryDirectory() as path:
            root = Path(path).resolve()
            graph = root / "program.spg.json"
            index, next_id, fields = seed(self.binary, graph)
            before = graph.read_bytes()
            with patch.dict(os.environ, {"MIZUME_Z3": str(root / "missing-z3")}):
                reply, linear = call(self.binary, graph, "deliver", dict(revision=1, edits=[], output="serial"))
                self.assertFalse(reply["isError"], linear)
                reply, optimized = call(self.binary, graph, "deliver",
                                        dict(revision=1, edits=[], output="parallel", fold_parallel_lanes=4))
                self.assertFalse(reply["isError"], optimized)
            self.assertEqual(optimized["fold_parallel"]["copy_folds"], 1)
            self.assertEqual(graph.read_bytes(), before)

            input_file, output = root / "input", root / "result"
            inputs = (
                b"",
                b"\r\n",
                b"x" * (WINDOW // 4 - 1) + b"\r\n" + b"x" * WINDOW,
                b"x" * (WINDOW - 1) + b"\r\n" + b"x" * WINDOW,
                b"\r\n" + b"x" * WINDOW + b"!" + b"x" * WINDOW,
            )
            for data in inputs:
                input_file.write_bytes(data)
                found = data.rfind(b"\r\n")
                expected = -1
                if found >= 0 and found > data.rfind(b"!"):
                    position = found + OFFSET + 1
                    expected = (position + 2**31) % 2**32 - 2**31
                for program in ("serial", "parallel"):
                    execution = run([root / program, input_file, output], capture_output=True, timeout=10)
                    self.assertEqual(execution.returncode, 0, execution)
                    self.assertEqual(output.read_text(), str(expected))
            with input_file.open("wb") as file:
                file.truncate(3 * WINDOW + 1)
            for program in ("serial", "parallel"):
                output.write_text("keep")
                execution = run([root / program, input_file, output], capture_output=True, timeout=10)
                self.assertEqual(execution.returncode, 65, execution)
                self.assertEqual(output.read_text(), "keep")

            # A two-word update remains sequential. It cannot be represented
            # by copying one incoming word and adding a constant.
            nodes = json.loads(graph.read_text())["nodes"]
            original = nodes[str(index)]
            state = nodes[str(original["value"])]["binding"]
            changes = GraphEdits(1, next_id)
            left = changes.node(**original)
            right = get(changes, state, fields[2])
            changes.requests.append(dict(op="replace", id=index, node=dict(
                kind="binary", op="add", left=left, right=right)))
            with patch.dict(os.environ, {"MIZUME_Z3": str(root / "missing-z3")}):
                reply, fallback = call(self.binary, graph, "deliver", dict(
                    revision=1, edits=changes.requests[1:], output="fallback", fold_parallel_lanes=4))
            self.assertFalse(reply["isError"], fallback)
            self.assertNotIn("copy_folds", fallback["fold_parallel"])
            input_file.write_bytes(b"\r\n")
            execution = run([root / "fallback", input_file, output], capture_output=True, timeout=10)
            self.assertEqual(execution.returncode, 0, execution)
            self.assertEqual(output.read_text(), str(OFFSET))


    def test_exact_range_matches_near_read_and_parallel_boundaries(self):
        with TemporaryDirectory() as path:
            root = Path(path).resolve()
            graph = root / "program.spg.json"
            seed(self.binary, graph, reset_outside=(32, 223))
            reply, compiled = call(self.binary, graph, "deliver", dict(
                revision=1, edits=[], output="range", fold_parallel_lanes=4))
            self.assertFalse(reply["isError"], compiled)
            self.assertEqual(compiled["fold_parallel"]["copy_folds"], 1)
            data, output = root / "input", root / "result"
            for boundary in (WINDOW // 4 - 1, WINDOW // 4, WINDOW - 1, WINDOW):
                for byte in (31, 32, 223, 224):
                    data.write_bytes(b"\r\n" + b" " * (boundary - 2)
                                     + bytes([byte]) + b"x" * WINDOW)
                    result = run([compiled["artifact"]["output"], data, output], capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result)
                    expected = OFFSET + 1 if byte in (32, 223) else -1
                    self.assertEqual(output.read_text(), str(expected), (boundary, byte))
