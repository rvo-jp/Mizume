"""Build the shipped program and check its CLI, typed imports and output primitives."""

import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, ROOT, call, observe_stop_before_eof, regression_binary

LIBRARY = ROOT / "stdlib/text.spg.json"
FILE_STATUS = ROOT / "stdlib/io.spg.json"
APP = ROOT / "apps/delimited-check/checker.component.json"


class DelimitedCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compiler = regression_binary()
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name).resolve()
        cls.library = cls.root / LIBRARY.name
        copyfile(LIBRARY, cls.library)
        copyfile(FILE_STATUS, cls.root / FILE_STATUS.name)
        cls.graph = cls.root / "checker.spg.json"
        copyfile(APP, cls.root / APP.name)
        reply, evidence = call(cls.compiler, cls.graph, "deliver", dict(
            revision=0, edits=[dict(op="assemble_component", component=APP.name)],
            output="delimited-check"))
        if reply["isError"]:
            raise ValueError(evidence)
        cls.executable = cls.root / "delimited-check"

    @staticmethod
    def pinned(snapshot):
        return dict(snapshot=snapshot.name, sha256=sha256(snapshot.read_bytes()).hexdigest())

    def relayout(self, filename):
        candidate = self.root / filename
        copyfile(self.library, candidate)
        snapshot = json.loads(candidate.read_bytes())
        nodes = snapshot["nodes"]
        state_id, layout = next((int(id), node) for id, node in nodes.items()
                                if node.get("kind") == "record_type" and node["name"] == "delimited_state")
        initial = next(node for node in nodes.values()
                       if node.get("kind") == "function" and node["name"] == "initial")
        seed_id = initial["result"]
        seed = nodes[str(seed_id)]
        offset = next(slot for slot in seed["fields"] if nodes[str(slot["field"])]["name"] == "offset")
        initial_offset = nodes[str(offset["value"])]
        fields = [dict(slot, value=snapshot["next_id"]) if slot == offset else slot
                  for slot in seed["fields"]]
        reply, checked = call(self.compiler, candidate, "apply", dict(
            revision=snapshot["revision"], edits=[
                dict(op="replace", id=state_id, node=dict(layout, fields=layout["fields"][::-1])),
                dict(op="insert", node=initial_offset),
                dict(op="replace", id=seed_id, node=dict(seed, fields=fields)),
                dict(op="remove", id=offset["value"]),
            ]))
        self.assertFalse(reply["isError"], checked)
        return candidate

    def update_module(self, candidate):
        return dict(op="update_module", module="delimited",
                    **{"from": self.pinned(self.library), "to": self.pinned(candidate)})

    def check_report(self, data, tab_mode, expected):
        input_path = self.root / "input"
        input_path.write_bytes(data)
        result = run([self.executable, "--format", "tsv" if tab_mode else "csv", input_path],
                     capture_output=True, timeout=12)
        failed = expected["error"] is not None
        self.assertEqual(result.returncode, 65 if failed else 0, result)
        self.assertEqual(json.loads(result.stderr if failed else result.stdout), expected)
        self.assertEqual(result.stdout if failed else result.stderr, b"")
        self.assertEqual(input_path.read_bytes(), data)

    def test_csv_and_quoted_tsv_agree_with_an_independent_reader(self):
        random = Random(27)
        alphabet = ["", "alpha", "東京", 'double"quote', "comma,tab\t", "line\r\nbreak"]
        for tab_mode in (False, True):
            delimiter = "\t" if tab_mode else ","
            for width in (1, 2, 8):
                for _ in range(5):
                    stream = StringIO(newline="")
                    records = [[random.choice(alphabet) for _ in range(width)]
                               for _ in range(random.randrange(0, 10))]
                    csv.writer(stream, delimiter=delimiter).writerows(records)
                    data = stream.getvalue()
                    self.assertEqual(list(csv.reader(StringIO(data, newline=""), delimiter=delimiter)), records)
                    self.check_report(data.encode(), tab_mode,
                                      dict(records=len(records), columns=width if records else 0,
                                           error=None, byte=None))

    def test_rejects_a_malformed_record_while_standard_input_stays_open(self):
        observed = observe_stop_before_eof([self.executable, "--format", "csv", "-"], b'a,b\n"x"z')
        self.assertEqual((observed.returncode, observed.stdout), (65, b""))
        self.assertEqual(json.loads(observed.stderr),
                         dict(records=1, columns=2, error="unexpected_byte_after_quote", byte=7))

    def test_reports_first_error_at_a_byte_offset(self):
        cases = (
            (b'a"z,b', 0, 0, "quote_in_unquoted_field", 1),
            (b'"a"z,b', 0, 0, "unexpected_byte_after_quote", 3),
            (b"a,b\r", 0, 0, "bare_carriage_return", 3),
            (b"a,b\rX", 0, 0, "bare_carriage_return", 3),
            (b'a,b\n"ab', 1, 2, "unclosed_quote", 7),
            (b"a,b\n1\n", 1, 2, "inconsistent_column_count", 5),
            (b'a,b\n"\x00"', 1, 2, "nul_byte", 5),
            (b'a,b\n\n', 1, 2, "inconsistent_column_count", 4),
        )
        for text, records, columns, reason, offset in cases:
            with self.subTest(text=text):
                self.check_report(text, False, dict(records=records, columns=columns, error=reason, byte=offset))
        self.check_report(b"\n", False, dict(records=1, columns=1, error=None, byte=None))
        self.check_report(b"a,b\n1,", False, dict(records=2, columns=2, error=None, byte=None))

    def test_handles_split_crlf_and_a_field_larger_than_a_materialized_buffer(self):
        prefix = b'a,b\r\n'
        boundary = 128 * 1024
        data = prefix + b"x" * (boundary - len(prefix) - 3) + b",y\r\n"
        self.assertEqual(data[boundary - 1:boundary + 1], b"\r\n")
        accepted = dict(records=2, columns=2, error=None, byte=None)
        self.check_report(data, False, accepted)
        data = prefix + b'"' + b"x" * (9 * 1024 * 1024) + b'\r\nlong",y\r\n'
        self.check_report(data, False, accepted)

    def test_utf8_validation_and_initial_bom(self):
        accepted = dict(records=1, columns=2, error=None, byte=None)
        self.check_report(b'\xef\xbb\xbf"a,b",c', False, accepted)
        self.check_report(b"\xef\xbb\xbf", False, dict(accepted, records=0, columns=0))
        self.check_report("\ufefea,b".encode(), False, accepted)
        self.check_report("x\ufeff,b".encode(), False, accepted)
        boundary = 128 * 1024
        self.check_report(b"x" * (boundary - 1) + "𐀀,b".encode(), False, accepted)
        for text, offset in (
            (b"\x80", 0), (b"\xc0\x80", 0), (b"\xe0\x9f\x80", 1),
            (b"\xed\xa0\x80", 1), (b"\xf0\x8f\x80\x80", 1),
            (b"\xf4\x90\x80\x80", 1), (b"\xef\xbb", 2),
            (b"x" * (boundary - 1) + b"\xf0\x8f", boundary),
        ):
            with self.subTest(offset=offset, tail=text[-4:]):
                self.check_report(text, False,
                    dict(records=0, columns=0, error="invalid_utf8", byte=offset))
        self.check_report(b"a\r\xff", False,
                          dict(records=0, columns=0, error="bare_carriage_return", byte=1))

    def test_help_named_arguments_and_file_failures(self):
        help_result = run([self.executable, "--help"], capture_output=True, timeout=8)
        self.assertEqual((help_result.returncode, help_result.stderr), (0, b""))
        self.assertIn(b"--format csv|tsv INPUT", help_result.stdout)
        for args in ([], ["--format"], ["--format", "json", "file"],
                     ["--format", "csv", "--format", "tsv", "file"], ["file", "--unknown"]):
            with self.subTest(args=args):
                result = run([self.executable, *args], capture_output=True, timeout=8)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (64, b"", help_result.stdout))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            name = "--data.csv"
            (root / name).write_bytes(b"x,y")
            result = run([self.executable, "--format", "csv", "--", name], cwd=root,
                         capture_output=True, timeout=8)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            self.assertEqual(json.loads(result.stdout),
                             dict(records=1, columns=2, error=None, byte=None))

            large = root / "large.csv"
            with large.open("wb") as output:
                output.truncate(1024**3 + 1)
            for file, code, error in ((root / "missing", 74, "read_failed"),
                                      (root, 74, "read_failed"), (large, 65, "read_limit")):
                with self.subTest(file=file):
                    result = run([self.executable, file, "--format", "csv"],
                                 capture_output=True, timeout=8)
                    self.assertEqual((result.returncode, result.stdout), (code, b""))
                    self.assertEqual(json.loads(result.stderr),
                                     dict(records=0, columns=0, error=error, byte=None))

    def test_rejects_inconsistent_cli_and_read_failure_declarations(self):
        graph = self.root / "invalid-declarations.spg.json"
        copyfile(self.graph, graph)
        before = graph.read_bytes()
        snapshot = json.loads(before)
        nodes = [(int(id), node) for id, node in snapshot["nodes"].items()]
        cli_id, cli = next(pair for pair in nodes if pair[1]["kind"] == "command_line")
        fold_id, fold = next(pair for pair in nodes if pair[1]["kind"] == "fold_file")
        example_id, example = next(pair for pair in nodes if "argv" in pair[1])
        for id, changed, code in (
            (cli_id, dict(cli, choice=dict(cli["choice"], option="--help")), "invalid_command_line"),
            (fold_id, dict(fold, status=cli["choice"]["parameter"]), "invalid_fold_status"),
            (example_id, dict(example, argv=["--format", "csv", "../data"]), "invalid_executable_argv"),
        ):
            with self.subTest(code=code):
                edits = [dict(op="replace", id=id, node=changed)]
                if id == example_id:
                    edits.insert(0, dict(op="set_requirement_retained", id=id, retained=False))
                reply, refusal = call(self.compiler, graph, "apply",
                                      dict(revision=snapshot["revision"], edits=edits))
                self.assertTrue(reply["isError"], refusal)
                self.assertIn(code, [item["code"] for item in refusal["diagnostics"]])
                self.assertEqual(graph.read_bytes(), before)

    def test_writes_text_and_full_width_integers_to_the_selected_stream(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory) / "stream.spg.json"
            e = GraphEdits()
            buffer = e.node("byte_buffer", name="buffer")
            text = e.node("append_text", buffer=buffer, text='日本語"\\\x00\n')
            number = e.node("append_size", buffer=buffer, value=e.node("size", value=str(2**64 - 1)))
            stream = e.node("write_stream", buffer=buffer, stream="stderr")
            entry = e.node("function", name="entry", params=[], returns="i32", result=e.integer(0),
                           body=e.node("block", statements=[buffer, text, number, stream]))
            e.requests.append(dict(op="set_entry", entry=entry))
            e.commit(self.compiler, graph)
            reply, built = call(self.compiler, graph, "build", dict(output="streams"))
            self.assertFalse(reply["isError"], built)
            result = run([graph.parent / "streams"], capture_output=True, timeout=8)
            self.assertEqual((result.returncode, result.stdout), (0, b""))
            self.assertEqual(result.stderr, '日本語"\\\x00\n'.encode() + b"18446744073709551615")
            reply, report = call(self.compiler, graph, "overview", dict(include_file_effects=True, names=["entry"]))
            self.assertFalse(reply["isError"], report)
            self.assertEqual(report["roots"][0]["file_effects"],
                             {"stream_write": {"function": entry, "operation": stream}})

    def test_import_remaps_ids_and_refuses_a_changed_library_atomically(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            graph = root / "client.spg.json"
            source = root / LIBRARY.name
            copyfile(LIBRARY, source)
            e = GraphEdits()
            local = e.function("local", [], e.integer(42))
            e.commit(self.compiler, graph)
            original = graph.read_bytes()
            op = dict(op="import_module", snapshot=source.name, module="delimited",
                      sha256=sha256(source.read_bytes()).hexdigest())
            with source.open("ab") as file:
                file.write(b"\n")
            reply, rejection = call(self.compiler, graph, "apply", dict(revision=1, edits=[op]))
            self.assertTrue(reply["isError"], rejection)
            self.assertEqual(rejection["diagnostics"][0]["code"], "module_snapshot_changed")
            self.assertEqual(graph.read_bytes(), original)
            copyfile(LIBRARY, source)
            reply, applied = call(self.compiler, graph, "apply", dict(revision=1, edits=[op]))
            self.assertFalse(reply["isError"], applied)
            exported = applied["refactorings"][0]["imported_module"]["exports"]
            self.assertEqual(set(exported), {"initial", "step_csv", "step_tsv", "has_error", "finish", "error_kind"})
            snapshot = json.loads(graph.read_bytes())
            self.assertEqual(snapshot["nodes"][str(local)]["name"], "local")
            before_decl = json.loads(LIBRARY.read_bytes())
            original_initial = next(int(id) for id, node in before_decl["nodes"].items()
                                    if node.get("name") == "initial")
            self.assertGreater(exported["initial"], original_initial)
            record_id = snapshot["nodes"][str(exported["initial"])]["returns"]["record"]
            self.assertEqual(snapshot["nodes"][str(record_id)]["name"], "delimited_state")
            saved = graph.read_bytes()
            reply, rejection = call(self.compiler, graph, "apply", dict(revision=2, edits=[op]))
            self.assertTrue(reply["isError"], rejection)
            self.assertEqual(rejection["diagnostics"][0]["code"], "module_already_present")
            self.assertEqual(graph.read_bytes(), saved)

    def test_module_pin_ignores_unrelated_code_and_checks_transitive_dependencies(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            library = root / LIBRARY.name
            prior = root / "previous.spg.json"
            project = root / "check.spg.json"
            copyfile(LIBRARY, library)
            copyfile(LIBRARY, prior)
            copyfile(APP, root / APP.name)
            copyfile(FILE_STATUS, root / FILE_STATUS.name)

            def pin(path, module):
                reply, observed = call(self.compiler, path, "overview", dict(view="module_pin", module=module))
                self.assertFalse(reply["isError"], observed)
                self.assertEqual(observed["scope"], "module")
                return dict(snapshot=path.name, scope="module", sha256=observed["sha256"])

            def rename_variant(name, replacement):
                snapshot = json.loads(library.read_bytes())
                id, node = next((int(id), node) for id,node in snapshot["nodes"].items()
                                if node["kind"] == "choice_variant" and node["name"] == name)
                reply, checked = call(self.compiler, library, "apply", dict(
                    revision=snapshot["revision"], edits=[dict(op="replace", id=id, node=node | {"name": replacement})]))
                self.assertFalse(reply["isError"], checked)

            same = pin(library, "delimited")
            changed = pin(library, "json")
            rename_variant("duplicate", "ambiguous")
            self.assertEqual(pin(library, "delimited"), same)
            self.assertNotEqual(pin(library, "json"), changed)
            with library.open("ab") as content:
                content.write(b"\n")
            self.assertEqual(pin(library, "delimited"), same)

            reply, delivered = call(self.compiler, project, "deliver", dict(
                revision=0, edits=[dict(op="assemble_component",component=APP.name)],output="check"))
            self.assertFalse(reply["isError"], delivered)
            self.assertEqual(len(delivered["verified_requirements"]), 10)
            update = dict(op="update_module", module="delimited",
                          **{"from": pin(prior, "delimited"), "to": same})
            reply, delivered = call(self.compiler, project, "deliver", dict(
                revision=1,edits=[update],output="checked-update"))
            self.assertFalse(reply["isError"], delivered)
            self.assertEqual(delivered["changes"], dict(added=[], removed=[], updated=[]))
            self.assertEqual(len(delivered["verified_requirements"]), 10)

            rename_variant("complete", "character_boundary")
            self.assertNotEqual(pin(library, "delimited"), same)
            rejected_project = root / "rejected.spg.json"
            request = dict(op="import_module",module="delimited",**same)
            reply, refusal = call(self.compiler, rejected_project, "apply", dict(revision=0,edits=[request]))
            self.assertTrue(reply["isError"], refusal)
            self.assertEqual(refusal["diagnostics"][0]["code"], "module_snapshot_changed")
            self.assertFalse(rejected_project.exists())

    def test_component_builds_with_different_internal_node_counts(self):
        candidate = self.relayout("larger-text.spg.json")
        saved = json.loads(candidate.read_bytes())
        nodes = saved["nodes"]
        initial = next(node for node in nodes.values()
                       if node.get("kind") == "function" and node["name"] == "initial")
        seed = nodes[str(initial["result"])]
        offset = next(slot for slot in seed["fields"] if nodes[str(slot["field"])]["name"] == "offset")
        e = GraphEdits(saved["revision"], saved["next_id"])
        same_zero = e.binary("size_add", offset["value"], e.node("size", value=0))
        fields = [dict(slot, value=same_zero) if slot == offset else slot for slot in seed["fields"]]
        e.requests.append(dict(op="replace", id=initial["result"], node=dict(seed, fields=fields)))
        e.commit(self.compiler, candidate)

        component = self.root / "larger.component.json"
        program = json.loads(APP.read_bytes())
        program["dependencies"][0]["source"] = self.pinned(candidate)
        component.write_text(json.dumps(program))
        compiled = self.root / "larger-check.spg.json"
        reply, built = call(self.compiler, compiled, "deliver", dict(
            revision=0, edits=[dict(op="assemble_component", component=component.name)],
            output="larger-check"))
        self.assertFalse(reply["isError"], built)
        baseline = json.loads(self.graph.read_bytes())
        after = json.loads(compiled.read_bytes())
        self.assertEqual(len(after["nodes"]), len(baseline["nodes"]) + 2)
        self.assertNotEqual(after["entry"], baseline["entry"])
        self.assertEqual(len(built["verified_requirements"]), 10)

    def test_component_reuses_the_same_pinned_module_in_the_target(self):
        graph = self.root / "already-imported.spg.json"
        imported = dict(op="import_module", module="delimited", **self.pinned(self.library))
        reply, result = call(self.compiler, graph, "apply", dict(revision=0, edits=[imported]))
        self.assertFalse(reply["isError"], result)
        reply, released = call(self.compiler, graph, "deliver", dict(
            revision=1, edits=[dict(op="assemble_component", component=APP.name)],
            output="reused-module"))
        self.assertFalse(reply["isError"], released)
        baseline = json.loads(self.graph.read_bytes())
        after = json.loads(graph.read_bytes())
        self.assertEqual(after["nodes"], baseline["nodes"])
        self.assertEqual(after["entry"], baseline["entry"])

    def test_unsatisfied_component_links_leave_the_open_draft_empty(self):
        graph = self.root / "broken-components.spg.json"
        result = []
        for reference, error in (
            ("missing", "unresolved_component_reference"),
            ("opaque", "unresolved_component_binding"),
        ):
            path = self.root / f"{reference}.component.json"
            component = json.loads(APP.read_bytes())
            if reference == "missing":
                component["entry"] = 9999
            else:
                component["dependencies"][0]["bindings"]["9999"] = dict(
                    kind="return_field", function="initial", name="error")
            path.write_text(json.dumps(component))
            result.append((path.name, error))
        requests = [{"op":"begin", "revision":0}]
        for file, _ in result:
            requests.extend([dict(op="assemble_component", component=file),
                             dict(op="inspect", view="draft")])
        run_session = run([self.compiler, "session", graph], cwd=self.root,
                          capture_output=True, text=True, timeout=10,
                          input="".join(json.dumps(row) + "\n" for row in requests))
        self.assertEqual(run_session.returncode, 0, run_session)
        began, *replies = map(json.loads, run_session.stdout.splitlines())
        self.assertTrue(began["ok"])
        for (_, code), rejected, draft in zip(result, replies[::2], replies[1::2]):
            self.assertFalse(rejected["ok"], rejected)
            self.assertEqual(rejected["diagnostics"][0]["code"], code)
            self.assertEqual(draft["result"]["nodes"], {})
            self.assertEqual(draft["result"]["next_id"], 1)

    def test_named_diagnostics_render_their_json_label_from_the_declaration(self):
        graph = self.root / "named-diagnostic.spg.json"
        e = GraphEdits()
        label = 'Quoted "message"\n東京'
        normal = e.node("choice_variant", name="ok", code=0)
        problem = e.node("choice_variant", name=label, code=47)
        category = e.node("choice_type", name="diagnostic", variants=[normal, problem])
        raw, = e.parameters(["raw"])
        read_code = e.read(raw)
        value = e.node("choice_from_code", value=read_code, choice=category, fallback=normal)
        chosen = e.node("let", name="diagnostic", ty=dict(choice=category), value=value)
        buffer = e.node("byte_buffer", name="message")
        append = e.node("append_choice_json", buffer=buffer, choice=category, value=e.read(chosen))
        write = e.node("write_stream", buffer=buffer, stream="stdout")
        entry = e.node("function", name="entry", params=[raw], returns="i32", result=e.integer(0),
                       body=e.node("block", statements=[chosen, buffer, append, write]))
        e.requests.append(dict(op="set_entry", entry=entry))
        for code, name in ((47, label), (94, "ok")):
            e.node("requirement", statement="Render the declared label", targets=[entry],
                   retained=True, exit_code=0, inputs=[code],
                   streams=dict(stdout=json.dumps(name, ensure_ascii=False), stderr=""))
        e.commit(self.compiler, graph)
        reply, released = call(self.compiler, graph, "deliver", dict(
            revision=1, edits=[], output="named-diagnostic"))
        self.assertFalse(reply["isError"], released)
        self.assertEqual(len(released["verified_requirements"]), 2)

        before = graph.read_bytes()
        different = GraphEdits(1, e.next_id)
        foreign = different.node("choice_variant", name="ok", code=0)
        different.node("choice_type", name="another_type", variants=[foreign])
        different.requests.append(dict(op="replace", id=value, node=dict(
            kind="choice_from_code", value=read_code, choice=category, fallback=foreign)))
        reply, rejected = call(self.compiler, graph, "apply", dict(revision=1, edits=different.requests[1:]))
        self.assertTrue(reply["isError"], rejected)
        self.assertIn("invalid_choice_variant", [item["code"] for item in rejected["diagnostics"]])
        self.assertEqual(graph.read_bytes(), before)

    def test_partial_update_keeps_other_fields_and_evaluates_the_base_first(self):
        graph = self.root / "partial-evaluation.spg.json"
        e = GraphEdits()
        left = e.node("record_field", name="left", ty="i32")
        right = e.node("record_field", name="right", ty="i32")
        record = e.node("record_type", name="pair", fields=[left, right])
        ty = dict(record=record)

        def emit_then_return(name, ty, result):
            buffer = e.node("byte_buffer", name="message")
            append = e.node("append_text", buffer=buffer, text=name + "\n")
            write = e.node("write_stream", buffer=buffer, stream="stdout")
            return e.node("function", name=name, params=[], returns=ty, result=result,
                          body=e.node("block", statements=[buffer, append, write]))

        seed = e.node("record_value", record=record, fields=[
            dict(field=left, value=e.integer(1)), dict(field=right, value=e.integer(7))])
        base = emit_then_return("base", ty, seed)
        replacement = emit_then_return("replacement", "i32", e.integer(2))
        update = dict(kind="record_update", record=record,
                      base=e.node("call", function=base, args=[]),
                      fields=[dict(field=left, value=e.node("call", function=replacement, args=[]))])
        update_id = e.node(**update)
        saved = e.node("let", name="state", ty=ty, value=update_id)
        new_left = e.node("record_get", value=e.read(saved), field=left)
        old_right = e.node("record_get", value=e.read(saved), field=right)
        code = e.binary("add", e.binary("multiply", new_left, e.integer(10)), old_right)
        entry = e.node("function", name="entry", params=[], returns="i32", result=code,
                       body=e.node("block", statements=[saved]))
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", statement="Evaluate the base and replacement once in order",
               retained=True, targets=[entry], exit_code=27,
               streams=dict(stdout="base\nreplacement\n", stderr=""))
        e.commit(self.compiler, graph)
        reply, released = call(self.compiler, graph, "deliver", dict(
            revision=1, edits=[], output="partial-evaluation"))
        self.assertFalse(reply["isError"], released)
        before = graph.read_bytes()
        repeated = dict(update, fields=update["fields"] + [dict(field=left, value=e.next_id)])
        reply, rejected = call(self.compiler, graph, "apply", dict(revision=1, edits=[
            dict(op="insert", node=dict(kind="i32", value=3)),
            dict(op="replace", id=update_id, node=repeated),
        ]))
        self.assertTrue(reply["isError"], rejected)
        self.assertIn("invalid_record_update", [row["code"] for row in rejected["diagnostics"]])
        self.assertEqual(graph.read_bytes(), before)

    def test_releases_a_relaid_out_module_without_editing_the_cli(self):
        graph = self.root / "updated-check.spg.json"
        copyfile(self.graph, graph)
        before = json.loads(graph.read_bytes())
        variant = self.relayout("checker-reordered.spg.json")
        update = self.update_module(variant)
        reply, report = call(self.compiler, graph, "deliver", dict(
            revision=before["revision"], edits=[update], output="updated-check"))
        self.assertFalse(reply["isError"], report)
        receipt = report["refactorings"][0]["updated_module"]
        self.assertEqual(receipt["removed_nodes"], 1)
        after_bytes = graph.read_bytes()
        after = json.loads(after_bytes)
        self.assertEqual(after["entry"], before["entry"])
        self.assertEqual(after["nodes"][str(after["entry"])], before["nodes"][str(before["entry"])])
        for name, id in receipt["exports"].items():
            self.assertEqual(before["nodes"][str(id)]["name"], name)
            self.assertEqual(after["nodes"][str(id)]["returns"], before["nodes"][str(id)]["returns"])
        expected = sum("argv" in node for node in before["nodes"].values())
        self.assertEqual(len(report["verified_requirements"]), expected)

        reply, stale = call(self.compiler, graph, "apply", dict(revision=after["revision"], edits=[update]))
        self.assertTrue(reply["isError"], stale)
        self.assertEqual(stale["diagnostics"][0]["code"], "module_base_mismatch")
        self.assertEqual(graph.read_bytes(), after_bytes)

        back = dict(update, **{"from": update["to"], "to": update["from"]})
        reply, restored = call(self.compiler, graph, "deliver", dict(
            revision=after["revision"], edits=[back], output="restored-check"))
        self.assertFalse(reply["isError"], restored)
        self.assertEqual(restored["refactorings"][0]["updated_module"]["exports"], receipt["exports"])

    def test_rejects_a_changed_export_and_access_to_private_state(self):
        graph = self.root / "opaque-client.spg.json"
        copyfile(self.graph, graph)
        before = graph.read_bytes()
        base = json.loads(before)
        source = self.root / "renamed-export.spg.json"
        copyfile(self.library, source)
        renamed = json.loads(source.read_bytes())
        function, predicate = next((int(id), node) for id, node in renamed["nodes"].items()
                                   if node.get("kind") == "function" and node["name"] == "has_error")
        reply, edited = call(self.compiler, source, "apply", dict(revision=renamed["revision"], edits=[
            dict(op="replace", id=function, node=dict(predicate, name="new_predicate"))]))
        self.assertFalse(reply["isError"], edited)
        reply, rejected = call(self.compiler, graph, "apply", dict(
            revision=base["revision"], edits=[self.update_module(source)]))
        self.assertTrue(reply["isError"], rejected)
        self.assertEqual(rejected["diagnostics"][0]["code"], "module_api_changed")
        self.assertEqual(graph.read_bytes(), before)

        nodes = base["nodes"]
        initial, initial_node = next((int(id), node) for id, node in nodes.items()
                                     if node.get("kind") == "function" and node["name"] == "initial")
        record = initial_node["returns"]["record"]
        error = next(id for id in nodes[str(record)]["fields"] if nodes[str(id)]["name"] == "error")
        e = GraphEdits(base["revision"], base["next_id"])
        seed = e.node("call", function=initial, args=[])
        e.function("read_private_state", [], e.node("record_get", value=seed, field=error))
        reply, hidden = call(self.compiler, graph, "apply", dict(
            revision=base["revision"], edits=e.requests[1:]))
        self.assertTrue(reply["isError"], hidden)
        self.assertIn("opaque_record_access", [row["code"] for row in hidden["diagnostics"]])
        self.assertEqual(graph.read_bytes(), before)

    def test_rejects_an_unowned_function_dependency(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "library.spg.json"
            graph = root / "client.spg.json"
            e = GraphEdits()
            dependency = e.function("dependency", [], e.integer(1))
            adapter = e.function("adapter", [], e.node("call", function=dependency, args=[]))
            e.node("module", name="second", functions=[adapter], exports=[adapter])
            e.commit(self.compiler, source)
            op = dict(op="import_module", snapshot=source.name, module="second",
                      sha256=sha256(source.read_bytes()).hexdigest())
            reply, rejection = call(self.compiler, graph, "apply", dict(revision=0, edits=[op]))
            self.assertTrue(reply["isError"], rejection)
            self.assertEqual(rejection["diagnostics"][0]["code"], "module_dependency_unavailable")
            self.assertFalse(graph.exists())

    def test_reuses_shared_dependencies_and_keeps_them_after_an_update(self):
        graph = self.root / "package-client.spg.json"
        source = self.root / "package.spg.json"
        e = GraphEdits()
        old_value = e.integer(1)
        step = e.function("step", [], old_value)
        e.node("module", name="first", functions=[step], exports=[step])
        call_step = e.node("call", function=step, args=[])
        adapter = e.function("adapter", [], call_step)
        e.node("module", name="second", functions=[adapter], exports=[adapter])
        observer = e.function("observe", [], e.node("call", function=step, args=[]))
        e.node("module", name="third", functions=[observer], exports=[observer])
        e.commit(self.compiler, source)

        def import_module(name):
            return dict(op="import_module", module=name, **self.pinned(source))

        reply, receipt = call(self.compiler, graph, "apply", dict(
            revision=0, edits=[import_module(name) for name in ("first", "second", "third")]))
        self.assertFalse(reply["isError"], receipt)
        baseline = graph.read_bytes()
        installed = json.loads(baseline)["nodes"]
        refs = [edit["imported_module"] for edit in receipt["refactorings"]]
        self.assertEqual([node["name"] for node in installed.values() if node["kind"] == "module"],
                         ["first", "second", "third"])
        for reference, name in zip(refs[1:], ("adapter", "observe")):
            result = installed[str(reference["exports"][name])]["result"]
            self.assertEqual(installed[str(result)]["function"], refs[0]["exports"]["step"])

        def candidate(name, node, replacement):
            result = self.root / name
            copyfile(source, result)
            reply, outcome = call(self.compiler, result, "apply", dict(
                revision=1, edits=[dict(op="replace", id=node, node=replacement)]))
            self.assertFalse(reply["isError"], outcome)
            return result

        def update(target, candidate, revision=1):
            return call(self.compiler, graph, "apply", dict(revision=revision, edits=[
                dict(op="update_module", module=target,
                     **{"from": self.pinned(source), "to": self.pinned(candidate)})]))

        changed_dependency = candidate("pending-dependency.spg.json", old_value,
                                       dict(kind="i32", value=2))
        reply, refusal = update("second", changed_dependency)
        self.assertTrue(reply["isError"], refusal)
        self.assertEqual(refusal["diagnostics"][0]["code"], "module_base_mismatch")
        self.assertEqual(graph.read_bytes(), baseline)

        local_update = candidate("removed-dependency.spg.json", call_step, dict(kind="i32", value=3))
        reply, updated = update("second", local_update)
        self.assertFalse(reply["isError"], updated)
        second = updated["refactorings"][0]["updated_module"]
        self.assertEqual(second["exports"], refs[1]["exports"])
        after = json.loads(graph.read_bytes())["nodes"]
        original_step_id = str(refs[0]["exports"]["step"])
        self.assertEqual(after[original_step_id], installed[original_step_id])
        self.assertEqual(after[str(refs[0]["module"])], installed[str(refs[0]["module"])])
        for entry, expected in ((refs[0]["exports"]["step"], 1), (second["exports"]["adapter"], 3),
                                (refs[2]["exports"]["observe"], 1)):
            expression = after[str(after[str(entry)]["result"])]
            if expression["kind"] == "call":
                expression = after[str(after[str(expression["function"])]["result"])]
            self.assertEqual(expression, dict(kind="i32", value=expected))

        reply, updated = update("first", changed_dependency, revision=2)
        self.assertFalse(reply["isError"], updated)
        updated_nodes = json.loads(graph.read_bytes())["nodes"]
        step_result = str(updated_nodes[original_step_id]["result"])
        self.assertEqual(updated_nodes[step_result]["value"], 2)
        self.assertEqual(updated_nodes[str(refs[2]["module"])], after[str(refs[2]["module"])])

    def test_the_same_module_drives_a_separate_c_library_over_borrowed_bytes(self):
        graph = self.root / "borrowed.spg.json"
        edit = dict(op="import_module", snapshot=self.library.name, module="delimited",
                    sha256=sha256(self.library.read_bytes()).hexdigest())
        envelope, imported = call(self.compiler, graph, "apply", dict(revision=0, edits=[edit]))
        self.assertFalse(envelope["isError"], imported)
        exports = imported["refactorings"][0]["imported_module"]["exports"]
        snapshot = json.loads(graph.read_bytes())
        nodes = snapshot["nodes"]
        state_type = nodes[str(exports["initial"])]["returns"]
        report_type = nodes[str(exports["finish"])]["returns"]
        report_fields = nodes[str(report_type["record"])]["fields"]
        records = next(field for field in report_fields if nodes[str(field)]["name"] == "records")

        e = GraphEdits(snapshot["revision"], snapshot["next_id"])
        walk, *_ = e.byte_fold("walk_csv", exports["step_csv"], state_type)
        view = e.node("parameter", name="data", ty="byte_view")
        initial = e.node("call", function=exports["initial"], args=[])
        walked = e.node("call", function=walk, args=[initial, e.read(view)])
        report = e.node("call", function=exports["finish"], args=[walked])
        value = e.node("record_get", value=report, field=records)
        count = e.node("function", name="count_completed_csv_records", params=[view],
                       body=e.node("block", statements=[]), result=value, returns="size")
        e.node("module", name="borrowed_csv", functions=[walk, count], exports=[count])
        entry = e.node("c_export", symbol="count_completed_csv_records", function=count,
                       signature=dict(params=["const_bytes"], returns="size"))
        for data, expected in ((b"", 0), (b'col,other\r\n"a\nb",2', 2), (b"a,b\n1", 1)):
            e.node("requirement", statement="Return the number of completed CSV records",
                   targets=[entry], retained=True, inputs=[list(data)], expected_result={"size": expected})
        e.commit(self.compiler, graph)
        reply, evidence = call(self.compiler, graph, "verify", dict(strict=True, summary=True))
        self.assertFalse(reply["isError"], evidence)
        self.assertEqual(evidence["native_checks"], 3)
        variant = self.relayout("borrowed-reordered.spg.json")
        reply, updated = call(self.compiler, graph, "apply", dict(
            revision=2, edits=[self.update_module(variant)], verify=True))
        self.assertFalse(reply["isError"], updated)
        self.assertEqual(len(updated["verified_requirements"]), 3)
        self.assertEqual(json.loads(graph.read_bytes())["nodes"][str(count)]["result"], value)

    def test_deliver_refuses_an_output_change_with_the_same_exit_codes(self):
        graph = self.root / "changed-output.spg.json"
        copyfile(self.graph, graph)
        before = graph.read_bytes()
        snapshot = json.loads(before)
        (id, value), = [(int(id), node) for id, node in snapshot["nodes"].items()
                       if node["kind"] == "append_json_line"
                       and any(field.get("when") is not None for field in node["fields"])]
        fields = [dict(field, name="rows") if field["name"] == "records" else field
                  for field in value["fields"]]
        reply, refusal = call(self.compiler, graph, "deliver", dict(
            revision=snapshot["revision"], output="incorrect-report",
            edits=[dict(op="replace", id=id, node=dict(value, fields=fields))],
        ))
        self.assertTrue(reply["isError"], refusal)
        channels = set()
        for diagnostic in refusal["diagnostics"]:
            self.assertEqual(diagnostic["code"], "acceptance_failed")
            evidence = diagnostic["acceptance"]
            self.assertEqual(evidence["actual"]["code"], evidence["expected_exit_code"])
            channel = "stdout" if evidence["actual"]["code"] == 0 else "stderr"
            self.assertEqual(evidence["failed_streams"], [channel])
            channels.add(channel)
        self.assertEqual(channels, {"stdout", "stderr"})
        self.assertEqual(graph.read_bytes(), before)
        self.assertFalse((self.root / "incorrect-report").exists())

    def test_stream_capture_drains_large_outputs_and_distinguishes_a_prefix(self):
        graph = self.root / "capture.spg.json"
        e = GraphEdits()
        buffer = e.node("byte_buffer", name="data")
        grow = e.node("append_repeated_byte", buffer=buffer,
                      value=e.integer(97), count=e.integer(256 * 1024))
        out = e.node("write_stream", buffer=buffer, stream="stdout")
        err = e.node("write_stream", buffer=buffer, stream="stderr")
        entry = e.node("function", name="entry", params=[], returns="i32", result=e.integer(0),
                       body=e.node("block", statements=[buffer, grow, out, err]))
        e.requests.append(dict(op="set_entry", entry=entry))
        repeated = dict(byte=97, count=256 * 1024)
        files = dict(kind="requirement", retained=True, targets=[entry],
                     statement="Compare the full stream", exit_code=0)
        stdout = e.node(**dict(files, streams={"stdout": repeated}))
        e.node(**dict(files, streams={"stderr": repeated}))
        e.commit(self.compiler, graph)
        before = graph.read_bytes()
        reply, evidence = call(self.compiler, graph, "verify", dict(strict=True))
        self.assertFalse(reply["isError"], evidence)
        self.assertEqual(len(evidence["runs"]), 1)
        changes = [
            dict(op="set_requirement_retained", id=stdout, retained=False),
            dict(op="replace", id=stdout, node=dict(files, streams={"stdout": "a"})),
        ]
        reply, refusal = call(self.compiler, graph, "deliver",
                              dict(revision=1, edits=changes, output="unverified"))
        self.assertTrue(reply["isError"], refusal)
        diagnostic, = refusal["diagnostics"]
        self.assertEqual(diagnostic["acceptance"]["failed_streams"], ["stdout"])
        self.assertEqual(diagnostic["acceptance"]["actual"]["code"], 0)
        self.assertEqual(graph.read_bytes(), before)
