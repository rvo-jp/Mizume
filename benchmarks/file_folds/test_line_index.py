"""Validate a scoped native index, row loans, and the build/lookup boundary."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class LineIndexTests(unittest.TestCase):
    def test_copies_row_keys_and_exposes_only_sealed_lookups(self):
        compiler = regression_binary()
        with TemporaryDirectory() as temporary:
            graph = Path(temporary).resolve() / "index.spg.json"
            e = GraphEdits()

            def parameter(name, ty):
                return e.node("parameter", name=name, ty=ty)

            def local(name):
                return e.node("let", name=name, ty="i32", value=e.integer(0))

            def first_byte(row):
                return e.node("view_byte", view=e.read(row), index=e.node("size", value=0))

            def set_value(binding, value):
                return e.node("set", binding=binding, value=value)

            def block(*statements):
                return e.node("block", statements=list(statements))

            def choose(condition, yes, no):
                return e.node("if_value", condition=condition, returns="i32",
                              when_true=yes, when_false=no)

            build_path = parameter("build_path", "path")
            probe_path = parameter("probe_path", "path")
            build_status, rejected_state, result = [local(name) for name in ("build_status", "rejected", "result")]
            owner = e.node("line_index_binding", name="index")
            captured = e.node("line_index_binding", name="probe_index")
            build_state = parameter("line_number", "i32")
            source_row = parameter("source_row", "byte_view")
            key = e.read(source_row)
            build = e.node("fold_file", path=e.read(build_path), initial=e.integer(0), state=build_state,
                           status=build_status, max_buffer_bytes=7,
                           line=dict(binding=source_row, max_bytes=160, collect_index={
                               "key": key,
                               "flag": e.binary("equal", first_byte(source_row), e.integer(ord("T"))),
                               "reject_when": e.binary("equal", first_byte(source_row), e.integer(ord("#"))),
                               "when": e.node("if_value", returns="bool",
                                   condition=e.binary("equal", first_byte(source_row), e.integer(ord("!"))),
                                   when_true=e.node("bool", value=False),
                                   when_false=e.node("bool", value=True)),
                               "accept": e.binary("less_than", e.read(build_state), e.integer(5)),
                               "rejected_state": rejected_state,
                               "max_entries": 4,
                               "max_key_bytes": 128,
                           }),
                           update=e.binary("add", e.read(build_state), e.integer(1)))

            probe_state = parameter("total", "i32")
            probe_row = parameter("probe_row", "byte_view")
            lookup_key = e.read(probe_row)
            lookup = e.node("line_index_flag", index=captured, key=lookup_key)
            outcome = choose(e.binary("less_than", lookup, e.integer(0)), e.integer(100), e.integer(1))
            # A second probe of the same borrowed key distinguishes false from true.
            score = choose(e.binary("equal", e.node("line_index_flag", index=captured,
                                                   key=e.read(probe_row)), e.integer(0)),
                           e.integer(0), outcome)
            probe = e.node("fold_file", path=e.read(probe_path), initial=e.integer(0), state=probe_state,
                           update=e.binary("add", e.read(probe_state), score), max_buffer_bytes=7,
                           line=dict(binding=probe_row, max_bytes=160,
                                     index_capture=dict(binding=captured, **{"from": owner})))

            failure = choose(e.binary("equal", e.read(rejected_state), e.integer(0)),
                             e.read(build_status), e.integer(79))
            scope = e.node("with_line_index", binding=owner, build=build, body=block(set_value(result, probe)),
                           on_failure=block(set_value(result, failure)))
            entry = e.node("function", name="index_test", params=[build_path, probe_path],
                           returns="i32", body=block(build_status, rejected_state, result, scope),
                           result=e.read(result))
            e.requests.append(dict(op="set_entry", entry=entry))

            orange = "T-" + "orange" * 5
            cases = (
                (f"{orange}\nF-beta\nT-alpha\n", f"F-beta\nT-alpha\nmissing\n{orange}", 102),
                ("", "missing\n", 100),
                ("F-beta\nF-beta\n", "", 67),
                ("a\nb\nc\nd\ne\n", "", 65),
                ("T" * 129 + "\n", "", 65),
                ("T-alpha\n#reject\n", "", 79),
                ("T" * 128 + "\n", "T" * 128 + "\n", 1),
                ("Ta\nFb\nTc\nFd\n", "Tc\nFb\nTa\nFd\n", 2),
                ("Fa\nFa\nTb\nTc\n!skip\n", "", 79),
            )
            for seed, query, expected in cases:
                e.node("requirement", statement="Build the bounded owned index and probe a second input",
                       targets=[entry], retained=True, argv=["source", "probe"], exit_code=expected,
                       files={"setup": {"source": seed, "probe": query}})
            e.commit(compiler, graph)
            reply, evidence = call(compiler, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], evidence)
            self.assertEqual(evidence["native_checks"], len(cases))

            saved = graph.read_bytes()
            mutations = (
                (lookup, dict(kind="line_index_flag", index=owner, key=lookup_key),
                 "binding_out_of_scope"),
                (key, dict(kind="byte_view_literal", bytes=[42]), "invalid_line_index_origin"),
            )
            for target, value, error in mutations:
                with self.subTest(error=error):
                    reply, evidence = call(compiler, graph, "apply", dict(revision=1, edits=[
                        dict(op="replace", id=target, node=value),
                    ]))
                    self.assertTrue(reply["isError"], evidence)
                    self.assertIn(error, {diagnostic["code"] for diagnostic in evidence["diagnostics"]})
                    self.assertEqual(graph.read_bytes(), saved)
