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

    def test_copies_payloads_once_and_uses_them_only_during_the_current_row(self):
        compiler = regression_binary()
        with TemporaryDirectory() as temporary:
            graph = Path(temporary).resolve() / "payload.spg.json"
            edits = GraphEdits()

            def parameter(name, ty):
                return edits.node("parameter", name=name, ty=ty)

            def number(value):
                return edits.node("size", value=value)

            source = parameter("source", "path")
            query = parameter("query", "path")
            status = edits.node("let", name="status", ty="i32", value=edits.integer(0))
            owner = edits.node("line_index_binding", name="owner")
            captured = edits.node("line_index_binding", name="captured")
            row = parameter("row", "byte_view")
            state = parameter("state", "i32")
            key = edits.node("view_slice", view=edits.read(row), start=number(0), end=number(1))
            payload_source = edits.read(row)
            payload = edits.node("view_slice", view=payload_source, start=number(1),
                                 end=edits.node("view_len", view=edits.read(row)))
            build = edits.node(
                "fold_file", path=edits.read(source), state=state, initial=edits.integer(0),
                update=edits.read(state), status=status, max_buffer_bytes=3,
                line=dict(binding=row, max_bytes=32, collect_index=dict(
                    key=key, payload=dict(value=payload, max_bytes=16),
                    max_entries=4, max_key_bytes=16,
                )),
            )
            row = parameter("query_row", "byte_view")
            state = parameter("query_state", "i32")
            exists = parameter("exists", "bool")
            copied = parameter("copied", "byte_view")
            missing = edits.node(
                "if_value", returns="bool", condition=edits.read(exists),
                when_true=edits.node("bool", value=False), when_false=edits.node("bool", value=True),
            )
            eof_accept = edits.node("bool", value=True)
            probe = edits.node(
                "fold_file", path=edits.read(query), state=state, initial=edits.integer(0),
                update=edits.read(state), status=status, max_buffer_bytes=3,
                line=dict(binding=row, max_bytes=32, index_capture={
                    "binding": captured, "from": owner,
                    "probe": dict(key=edits.read(row), present=exists, value=copied),
                }),
                output=dict(stdout=True, max_bytes=128, keep_line=edits.node("bool", value=True),
                            accept=eof_accept, line_parts=[
                                dict(kind="view", value=edits.read(copied), when=edits.read(exists)),
                                dict(kind="literal", bytes=list(b"MISSING"), when=missing),
                            ]),
            )
            scope = edits.node(
                "with_line_index", binding=owner, build=build,
                body=edits.node("block", statements=[edits.node("discard", value=probe)]),
                on_failure=edits.node("block", statements=[]),
            )
            entry = edits.node("function", name="payload_test", params=[source, query], returns="i32",
                               body=edits.node("block", statements=[status, scope]), result=edits.read(status))
            edits.requests.append(dict(op="set_entry", entry=entry))
            cases = (
                ("Aabcdefghijklmnop\nB\nC\n", 0, "\nMISSING\nabcdefghijklmnop\n\n"),
                ("Aabcdefghijklmnopq\n", 65, ""),
                ("Ax\nAy\n", 67, ""),
            )
            for source_text, expected, stdout in cases:
                edits.node("requirement", statement="Respect the payload ceiling and distinguish absence",
                           targets=[entry], retained=True, argv=["source", "query"], exit_code=expected,
                           streams=dict(stdout=stdout, stderr=""),
                           files={"setup": {"source": source_text, "query": "B\nX\nA\nC\n"}})
            edits.commit(compiler, graph)
            reply, evidence = call(compiler, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], evidence)
            self.assertEqual(evidence["native_checks"], len(cases))

            saved = graph.read_bytes()
            mutations = (
                (payload_source, dict(kind="byte_view_literal", bytes=[42]), "invalid_line_index_origin"),
                (eof_accept, dict(kind="read", binding=exists), "binding_out_of_scope"),
            )
            for target, replacement, expected in mutations:
                with self.subTest(expected=expected):
                    reply, evidence = call(compiler, graph, "apply", dict(revision=1, edits=[
                        dict(op="replace", id=target, node=replacement),
                    ]))
                    self.assertTrue(reply["isError"], evidence)
                    self.assertIn(expected, {row["code"] for row in evidence["diagnostics"]})
                    self.assertEqual(graph.read_bytes(), saved)
