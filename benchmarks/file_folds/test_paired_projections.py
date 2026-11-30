"""Test the current and previous projection against the row each cursor loans."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class PairedProjectionTests(unittest.TestCase):
    def test_holds_one_projection_and_borrows_previous_windows(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = root / "pair.spg.json"
            compiler = regression_binary()
            e = GraphEdits()

            def param(name, ty):
                return e.node("parameter", name=name, ty=ty)

            def size(value):
                return e.node("size", value=value)

            def flag(value):
                return e.node("bool", value=value)

            def get(binding, field):
                return e.node("record_get", value=e.read(binding), field=field)

            def choose(ty, condition, yes, no):
                return e.node("if_value", returns=ty, condition=condition,
                              when_true=yes, when_false=no)

            def record(name, *fields):
                ids = [e.node("record_field", name=field, ty=ty) for field, ty in fields]
                return e.node("record_type", name=name, fields=ids), ids

            def construct(ty, fields, values):
                return e.node("record_value", record=ty, fields=[
                    dict(field=field, value=value) for field, value in zip(fields, values, strict=True)
                ])

            captured, (content, epoch) = record("captured", ("content", "byte_view"),
                                                ("epoch", "size"))
            loan = {"borrowed_record": captured}
            row, counter = param("row", "byte_view"), param("epoch", "size")
            parse = e.node("function", name="parse", params=[row, counter], returns=loan,
                           borrows_from=row, body=e.node("block", statements=[]),
                           result=construct(captured, (content, epoch), (e.read(row), e.read(counter))))
            summary, (tick, good) = record("summary", ("tick", "size"), ("good", "bool"))
            state = param("prior", {"record": summary})
            start = construct(summary, (tick, good), (size(0), flag(True)))
            paths = [param("file_" + side, "path") for side in ("left", "right")]
            expected_ticks = param("expected_ticks", "i32")

            def make_side(side, path):
                raw = param(side + "_line", "byte_view")
                is_present = param(side + "_present", "bool")
                previous = param(side + "_previous", "byte_view")
                was_present = param(side + "_previous_present", "bool")
                current = param(side + "_current", loan)
                prior = param(side + "_previous_projection", loan)
                source = e.read(raw)
                preparation = e.node("call", function=parse, args=[source, get(state, tick)])
                absent = e.node("call", function=parse, args=[e.read(raw), size(999)])
                spec = dict(path=e.read(path), binding=raw, present=is_present, stdin_max_bytes=4096,
                            previous=dict(binding=previous, present=was_present),
                            projection=dict(binding=current, value=preparation, absent=absent,
                                            previous=prior))
                values_match = e.binary("and",
                    e.node("view_equal", left=get(current, content), right=e.read(raw)),
                    e.node("view_equal", left=get(prior, content), right=e.read(previous)))
                absent_is_typed = choose("bool", e.read(was_present), flag(True),
                    e.binary("size_equal", get(prior, epoch), size(999)))
                return spec, current, source, e.binary("and", values_match, absent_is_typed)

            left, _, left_source, left_ok = make_side("left", paths[0])
            right, right_current, _, right_ok = make_side("right", paths[1])
            right["advance"] = choose("bool", e.read(left["present"]), flag(False), flag(True))
            epoch_on_right = choose("size", e.read(right["present"]),
                                    choose("size", e.binary("size_less_than", get(state, tick), size(3)),
                                           size(0), size(3)), size(999))
            epoch_ok = e.binary("size_equal", get(right_current, epoch), epoch_on_right)
            update = construct(summary, (tick, good), (
                e.binary("size_add", get(state, tick), size(1)),
                e.binary("and", get(state, good), e.binary("and", epoch_ok,
                                                         e.binary("and", left_ok, right_ok))),
            ))
            fold = e.node("fold_line_pair", left=left, right=right, initial=start, state=state,
                          update=update, max_buffer_bytes=7, max_line_bytes=2048)
            result = e.node("let", name="checked", ty={"record":summary}, value=fold)
            finished = e.binary("equal", e.node("size_low_i32", value=get(result, tick)),
                                e.read(expected_ticks))
            code = choose("i32", e.binary("and", get(result, good), finished), e.integer(0), e.integer(70))
            entry = e.node("function", name="check", params=[*paths, expected_ticks], returns="i32",
                           body=e.node("block", statements=[result]), result=code)
            e.requests.append(dict(op="set_entry", entry=entry))
            left_input = "a different long line\nb another long line"
            retained = "z" * 110 + "\nzz"
            for left_arg, right_input, ticks in (("left", retained, "4"), ("-", retained, "4"),
                                                  ("left", "", "2")):
                setup = {"right": right_input}
                observation = dict()
                if left_arg == "-":
                    observation["streams"] = {"stdin": left_input}
                else:
                    setup["left"] = left_input
                e.node("requirement", statement="Keep current and previous rows and the acquisition tick",
                       targets=[entry], retained=True, argv=[left_arg,"right",ticks],
                       exit_code=0, files={"setup":setup}, **observation)
            e.commit(compiler, graph)
            reply, observation = call(compiler, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], observation)
            self.assertEqual(observation["native_checks"], 3)

            saved = graph.read_bytes()
            reply, refused = call(compiler, graph, "apply", dict(revision=1, edits=[
                dict(op="replace", id=left_source, node=dict(kind="read",binding=right["binding"])),
            ]))
            self.assertTrue(reply["isError"], refused)
            self.assertIn("invalid_line_projection_origin", {item["code"] for item in refused["diagnostics"]})
            self.assertEqual(graph.read_bytes(), saved)
