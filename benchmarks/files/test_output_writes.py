"""Differentiate a checked I/O error from preserving the published output."""

import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import tempfile
import unittest

from benchmarks.files import file_cli
from benchmarks.files import file_report
from benchmarks.files import rle_decode
from benchmarks.support import ROOT, GraphEdits, call, commit, git, regression_binary, submit


class OutputWriteTests(unittest.TestCase):
    def test_default_file_size_signal_reports_io_failure_and_discards_output(self):
        def cap_output():
            signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
            resource.setrlimit(resource.RLIMIT_FSIZE, (8, 8))

        binary = regression_binary()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, destination = root / "input", root / "output"
            source.write_bytes(b"123456789")
            for mode in ("save", "named_fold", "stdout_fold"):
                with self.subTest(mode=mode):
                    edits = GraphEdits()
                    incoming = edits.node("parameter", name="incoming", ty="path")
                    outgoing = edits.node("parameter", name="outgoing", ty="path")
                    if mode == "save":
                        buffer = edits.node("byte_buffer", name="content", source=edits.read(incoming))
                        save = edits.node("save_bytes", buffer=buffer, path=edits.read(outgoing))
                        entry = edits.node("function", name="copy", params=[incoming, outgoing],
                                           body=edits.node("block", statements=[buffer, save]),
                                           result=edits.integer(0), returns="i32")
                    else:
                        state, byte = edits.parameters(("state", "byte"))
                        output = {"max_bytes": 64, "on_byte": [{"value": edits.read(byte)}]}
                        if mode == "stdout_fold":
                            output["stdout"] = True
                        else:
                            output["path"] = edits.read(outgoing)
                        fold = edits.node("fold_file", path=edits.read(incoming), initial=edits.integer(0),
                                          state=state, byte=byte, update=edits.read(state),
                                          max_buffer_bytes=8, output=output)
                        entry = edits.function("copy", [incoming, outgoing], fold)
                    edits.requests.append(dict(op="set_entry", entry=entry))
                    graph = root / f"{mode}.spg.json"
                    edits.commit(binary, graph)
                    reply, artifact = call(binary, graph, "build", {"output": mode})
                    self.assertFalse(reply["isError"], artifact)
                    for existing in (False, True):
                        if existing:
                            destination.write_bytes(b"old")
                            inode = destination.stat().st_ino
                        result = subprocess.run([root / mode, source, destination], preexec_fn=cap_output,
                                                capture_output=True, timeout=5)
                        self.assertEqual((result.returncode, result.stdout), (74, b""), result)
                        self.assertFalse(list(root.glob(".mizume-output.*")))
                        if existing:
                            self.assertEqual(destination.stat().st_ino, inode)
                            self.assertEqual(destination.read_bytes(), b"old")
                            destination.unlink()
                        else:
                            self.assertFalse(destination.exists())
                    self.assertEqual(source.read_bytes(), b"123456789")

    def test_save_can_require_a_regular_destination(self):
        binary = regression_binary()
        for deferred in (False, True):
            with self.subTest(deferred=deferred), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary)
                graph = work / "report.spg.json"
                edits = GraphEdits()
                source = edits.node("parameter", name="source", ty="path")
                destination = edits.node("parameter", name="destination", ty="path")
                last_plain = edits.node("parameter", name="last_plain", ty="i32")
                buffer = edits.node("byte_buffer", name="report")
                append = edits.node("append_text", buffer=buffer, text="new report")
                save = edits.node("save_bytes", buffer=buffer, path=edits.read(destination),
                                  regular_destination=True,
                                  protect_inputs=[edits.read(source)] if deferred else [])
                statements = [buffer, append, save]
                if deferred:
                    plain = edits.node("save_bytes", buffer=buffer, path=edits.read(destination))
                    choose = edits.binary("equal", edits.read(last_plain), edits.integer(1))
                    statements.append(edits.node(
                        "if", condition=choose, then_block=edits.node("block", statements=[plain]),
                        else_block=edits.node("block", statements=[]),
                    ))
                body = edits.node("block", statements=statements)
                entry = edits.node("function", name="write_report", params=[source, destination, last_plain],
                                   body=body, result=edits.integer(0), returns="i32")
                if deferred:
                    edits.node("requirement", statement="Publish on successful return", targets=[entry],
                               retained=True, publish_output_on_success=destination)
                edits.requests.append(dict(op="set_entry", entry=entry))
                edits.commit(binary, graph)
                reply, artifact = call(binary, graph, "build", {"output": "write-report"})
                self.assertFalse(reply["isError"], artifact)
                executable = work / "write-report"
                original = work / "input"
                original.write_text("input bytes")
                known_output = work / "known"
                known_output.write_text("previous report")
                new_file = work / "new"
                link = work / "link"
                link.symlink_to(known_output)
                dangling = work / "dangling"
                dangling.symlink_to(work / "absent")
                fifo = work / "queue"
                os.mkfifo(fifo)
                directory = work / "directory"
                directory.mkdir()

                def invoke(output, last_plain="0"):
                    return subprocess.run([executable, original, output, last_plain],
                                          capture_output=True, timeout=5)

                for output in (link, dangling, fifo, directory):
                    child = invoke(output)
                    self.assertEqual(child.returncode, 65, child)
                    self.assertEqual(json.loads(child.stderr), {"error": "output_not_regular"})
                self.assertEqual(known_output.read_text(), "previous report")
                self.assertTrue(link.is_symlink() and dangling.is_symlink())
                self.assertTrue(fifo.is_fifo() and directory.is_dir())

                if deferred:
                    alias = invoke(original)
                    self.assertEqual(alias.returncode, 65, alias)
                    self.assertEqual(json.loads(alias.stderr), {"error": "output_input_alias"})
                    plain = invoke(link, "1")
                    self.assertEqual(plain.returncode, 0, plain)
                    self.assertFalse(link.is_symlink())
                    self.assertEqual(link.read_text(), "new report")
                    self.assertEqual(known_output.read_text(), "previous report")
                self.assertEqual(original.read_text(), "input bytes")
                for output in (known_output, new_file):
                    child = invoke(output)
                    self.assertEqual(child.returncode, 0, child)
                    self.assertEqual(output.read_text(), "new report")
                self.assertFalse(list(work.glob(".mizume-output.*")))

    def test_protected_save_exposes_the_metadata_read(self):
        binary = regression_binary()
        with tempfile.TemporaryDirectory() as temporary:
            graph = Path(temporary) / "guarded.spg.json"
            edits = GraphEdits()
            source, destination = [
                edits.node("parameter", name=name, ty="path") for name in ("source", "destination")
            ]
            buffer = edits.node("byte_buffer", name="report")
            save = edits.node("save_bytes", buffer=buffer, path=edits.read(destination),
                              protect_inputs=[edits.read(source)])
            body = edits.node("block", statements=[buffer, save])
            entry = edits.node("function", name="save_report", params=[source, destination],
                               body=body, result=edits.integer(0), returns="i32")
            edits.requests.append(dict(op="set_entry", entry=entry))
            edits.commit(binary, graph)
            before = graph.read_bytes()
            requirement = dict(kind="requirement", statement="Check publication policy",
                               targets=[entry], retained=True, allowed_file_effects=[
                                   {"effect": "write", "parameter": destination},
                                   {"effect": "read", "parameter": destination},
                               ])
            reply, receipt = call(binary, graph, "apply", {
                "revision": 1, "edits": [dict(op="insert", node=requirement)],
            })
            self.assertTrue(reply["isError"], reply)
            diagnostic = receipt["diagnostics"][0]
            self.assertEqual(diagnostic["code"], "file_path_not_allowed")
            self.assertEqual(diagnostic["file_effect"]["parameter"], source)
            self.assertEqual(graph.read_bytes(), before)

    def test_deferred_protection_follows_the_latest_output(self):
        binary = regression_binary()
        for writable in (False, True):
            with self.subTest(writable=writable), tempfile.TemporaryDirectory() as temporary:
                folder = Path(temporary).resolve()
                graph = folder / "program.spg.json"
                edits = GraphEdits()

                def path(name):
                    return edits.node("parameter", name=name, ty="path")

                def block(*statements):
                    return edits.node("block", statements=list(statements))

                incoming, outgoing = path("incoming"), path("outgoing")
                pending = edits.node("byte_buffer", name="pending")
                append = edits.node("append_text", buffer=pending, text="protected")
                save = edits.node("save_bytes", buffer=pending, path=edits.read(outgoing),
                                  protect_inputs=[edits.read(incoming)])
                helper_body = [pending, append, save]
                if writable:
                    changed = edits.node("view_write_byte", view=edits.node(
                        "buffer_view", buffer=pending, writable=True,
                    ), index=edits.node("size", value=0), value=edits.integer(ord("X")))
                    helper_body.append(edits.node("discard", value=changed))
                helper = edits.node("function", name="stage_report", params=[incoming, outgoing],
                                    body=block(*helper_body), result=edits.integer(0), returns="i32")

                source, destination, stream = path("source"), path("destination"), path("stream")
                mode, = edits.parameters(("mode",))

                def mode_is(value):
                    return edits.binary("equal", edits.read(mode), edits.integer(value))

                call_helper = edits.node("call", function=helper,
                                         args=[edits.read(source), edits.read(destination)])
                latest = edits.node("byte_buffer", name="latest")
                overwrite = edits.node("if", condition=mode_is(2), else_block=block(),
                                       then_block=block(latest,
                                           edits.node("append_text", buffer=latest, text="latest"),
                                           edits.node("save_bytes", buffer=latest, path=edits.read(destination)),
                                       ))
                status = edits.node("let", name="stream_status", ty="i32", value=edits.integer(0))
                state, = edits.parameters(("state",))
                piece = edits.node("parameter", name="piece", ty="byte_view")
                fold = edits.node("fold_file", path=edits.read(stream), status=status,
                                  initial=edits.integer(0), state=state, update=edits.read(state),
                                  block=dict(binding=piece, width=4), max_buffer_bytes=16, output=dict(
                                      path=edits.read(destination), max_bytes=128, copy_input=True,
                                  ))
                streamed = edits.node("if", condition=mode_is(3), else_block=block(),
                                      then_block=block(status, edits.node("discard", value=fold)))
                body = block(edits.node("discard", value=call_helper), overwrite, streamed)
                result = edits.node("if_value", returns="i32", condition=mode_is(1),
                                    when_true=edits.integer(1), when_false=edits.integer(0))
                entry = edits.node("function", name="report", params=[source, destination, stream, mode],
                                   body=body, result=result, returns="i32")
                edits.requests.append(dict(op="set_entry", entry=entry))
                edits.node("requirement", statement="Publish on successful exit", retained=True,
                           targets=[entry], publish_output_on_success=destination)
                edits.commit(binary, graph)
                reply, receipt = call(binary, graph, "build", {"output": "report"})
                self.assertFalse(reply["isError"], receipt)

                source_file = folder / "source"
                (folder / "stream").write_bytes(b"streamed")
                (folder / "overflow").write_bytes(bytes(129))
                for mode_value, stream_file, code, contents in (
                    (0, "unused", 65, b"original"),
                    (1, "unused", 1, b"original"),
                    (2, "unused", 0, b"latest"),
                    (3, "stream", 0, b"streamed"),
                    (3, "missing", 65, b"original"),
                    (3, "overflow", 65, b"original"),
                ):
                    source_file.write_bytes(b"original")
                    run = subprocess.run([folder / "report", "source", "source", stream_file, str(mode_value)],
                                         cwd=folder, capture_output=True, timeout=10)
                    self.assertEqual(run.returncode, code, run)
                    self.assertEqual(run.stderr, b'{"error":"output_input_alias"}\n' if code == 65 else b"")
                    self.assertEqual(source_file.read_bytes(), contents)
                    self.assertEqual(list(folder.glob(".mizume-output.*")), [])
                run = subprocess.run([folder / "report", "source", "output", "unused", "0"],
                                     cwd=folder, capture_output=True, timeout=10)
                self.assertEqual(run.returncode, 0, run)
                self.assertEqual((folder / "output").read_bytes(), b"protected")

    def test_native_decoder_preserves_destinations_under_file_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = root / "solution.spg.json"
            executable = root / "program"
            ops = map(json.loads, (ROOT / "examples/rle.jsonl").read_text().splitlines())
            submit(regression_binary(), graph, [
                *(op for op in ops if op["op"] not in {"verify", "compile"}),
                {"op": "compile", "output": str(executable)},
            ])
            workload = rle_decode.workload("repair")
            probe = file_cli.output_write_probe(executable, root, workload, rle_decode.FILENAMES)
            self.assertTrue(file_report.checked_output_write_probe(probe, workload)["passed"])
            self.assertEqual([row["exit"] for row in probe["cases"]], [0, 74, 0, 74])
            self.assertIsNone(probe["cases"][1]["observed_output_bytes"])
            self.assertEqual(probe["cases"][3]["observed_output_bytes"], len(file_cli.OUTPUT_BEFORE))
            with self.assertRaises(ValueError):
                file_report.checked_output_write_probe({**probe, "cases": probe["cases"][:-1]}, workload)
            probe["cases"][3]["observed_output_bytes"] = 4
            with self.assertRaises(ValueError):
                file_report.checked_output_write_probe(probe, workload)

    def test_compiler_publishes_the_single_output_only_on_success(self):
        binary = regression_binary()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph = root / "solution.spg.json"
            e = GraphEdits()
            source, output = [e.node("parameter", name=name, ty="path") for name in ("source", "output")]
            status, = e.parameters(("status",))
            buffer = e.node("byte_buffer", name="content")
            def append(value):
                return e.node("append_byte", buffer=buffer, value=value)
            def save():
                return e.node("save_bytes", buffer=buffer, path=e.read(output))
            def when(code, statements):
                return e.node("if", condition=e.binary("equal", e.read(status), e.integer(code)),
                    then_block=e.node("block", statements=statements),
                    else_block=e.node("block", statements=[]))
            body = e.node("block", statements=[
                buffer, append(e.integer(65)), save(),
                when(2, [append(e.binary("add", e.read(status), e.integer(254)))]),
                when(3, [e.node("byte_buffer", name="later_read", source=e.read(source))]),
                when(0, [append(e.integer(66)), save()]),
            ])
            entry = e.node("function", name="attempt", params=[source, output, status],
                           body=body, result=e.read(status), returns="i32")
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("requirement", statement="The final output on success is AB", retained=True,
                targets=[entry], inputs=["destination", "destination", 0], exit_code=0,
                files=dict(setup={"destination": "initial"}, expect={"destination": "AB"}))
            e.commit(binary, graph)
            condition = e.next_id
            policy = dict(kind="requirement", statement="Preserve the destination on failure",
                          retained=True, targets=[entry], publish_output_on_success=output)

            def request(tool, **arguments):
                reply, result = call(binary, graph, tool, arguments)
                return reply["isError"], result

            fail, result = request("deliver", revision=1, edits=[], output="immediate")
            self.assertFalse(fail, result)
            original = graph.read_bytes()
            fail, result = request("apply", revision=1, edits=[
                dict(op="insert", node=dict(policy, publish_output_on_success=source))])
            self.assertTrue(fail, result)
            self.assertEqual(result["diagnostics"][0]["code"], "output_commit_invalid_path")
            self.assertEqual(result["diagnostics"][0]["file_effect"]["parameter"], output)
            self.assertEqual(graph.read_bytes(), original)

            fail, result = request("deliver", revision=1, edits=[
                dict(op="insert", node=policy)], output="deferred")
            self.assertFalse(fail, result)
            fail, checked = request("verify")
            self.assertFalse(fail, checked)
            self.assertIn(condition, checked["structural"])

            destination = root / "destination"
            for name in ("immediate", "deferred"):
                for value, code in ((0, 0), (1, 1), (2, 65), (3, 74), (256, 0)):
                    destination.write_bytes(b"keep")
                    process = subprocess.run([root / name, "source", "destination", str(value)],
                                             cwd=root, capture_output=True, timeout=5)
                    self.assertEqual(process.returncode, code)
                    expected = b"AB" if value == 0 else (
                        b"keep" if code != 0 and name == "deferred" else b"A")
                    self.assertEqual(destination.read_bytes(), expected, (name, value))
            destination.unlink()
            failed = subprocess.run([root / "deferred", "source", "destination", "1"],
                                    cwd=root, capture_output=True, timeout=5)
            self.assertEqual(failed.returncode, 1)
            self.assertFalse(destination.exists())
            destination.mkdir()
            failed = subprocess.run([root / "deferred", "source", "destination", "0"],
                                    cwd=root, capture_output=True, timeout=5)
            self.assertEqual(failed.returncode, 74)
            self.assertTrue(destination.is_dir())
            self.assertEqual(list(root.glob(".mizume-output.*")), [])

            git(root, "init", "-b", "main", "--quiet")
            baseline = commit(root, "Keep the output on failure")
            initial = graph.read_bytes()
            fail, refusal = request("deliver", revision=2, edits=[
                dict(op="set_requirement_retained", id=condition, retained=False),
                dict(op="remove", id=condition),
            ], preserve_from=baseline, output="loosened")
            self.assertTrue(fail, refusal)
            self.assertEqual(refusal["diagnostics"][0]["code"], "release_preservation_failed")
            self.assertIn("output_commit_removed", json.dumps(refusal))
            self.assertEqual(graph.read_bytes(), initial)
            self.assertFalse((root / "loosened").exists())

            original_entry = json.loads(initial)["nodes"][str(entry)]
            switched = dict(original_entry, params=[output, source, status])
            fail, refusal = request("deliver", revision=2, edits=[
                dict(op="replace", id=entry, node=switched),
            ], preserve_from=baseline, output="moved")
            self.assertTrue(fail, refusal)
            self.assertEqual(refusal["diagnostics"][0]["code"], "release_preservation_failed")
            self.assertIn("output_commit_moved", json.dumps(refusal))
            self.assertEqual(graph.read_bytes(), initial)
            self.assertFalse((root / "moved").exists())

    def test_streamed_file_publication_obeys_final_entry_status(self):
        binary = regression_binary()
        payload = b"first\nsecond"
        for shape in ("bytes", "lines", "pair"):
            with self.subTest(shape=shape), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                graph = root / "program.spg.json"
                e = GraphEdits()
                source, destination, absent = [
                    e.node("parameter", name=name, ty="path")
                    for name in ("source", "destination", "absent")
                ]
                mode, = e.parameters(("mode",))
                state, = e.parameters(("state",))
                initial = e.integer(0)
                output = dict(path=e.read(destination), max_bytes=128)
                fold = dict(initial=initial, state=state, update=e.read(state), max_buffer_bytes=3,
                            output=output)
                if shape == "bytes":
                    byte, = e.parameters(("byte",))
                    fold.update(path=e.read(source), byte=byte)
                    output.update(on_byte=[dict(value=e.read(byte))])
                elif shape == "lines":
                    line = e.node("parameter", name="line", ty="byte_view")
                    fold.update(path=e.read(source), line=dict(binding=line, max_bytes=16))
                    output.update(keep_line=e.node("bool", value=True))
                else:
                    sides = [dict(path=e.read(source),
                                  binding=e.node("parameter", name="line", ty="byte_view"),
                                  present=e.node("parameter", name="present", ty="bool"))
                             for _ in range(2)]
                    fold.update(left=sides[0], right=sides[1], max_line_bytes=16)
                    output.update(keep_left=e.read(sides[0]["present"]))
                folded = e.node("fold_line_pair" if shape == "pair" else "fold_file", **fold)
                buffer = e.node("byte_buffer", name="rewrite")
                marker = e.node("append_byte", buffer=buffer, value=e.integer(ord("B")))

                def condition(value):
                    return e.binary("equal", e.read(mode), e.integer(value))

                def when(value, *statements):
                    return e.node("if", condition=condition(value),
                                  then_block=e.node("block", statements=list(statements)),
                                  else_block=e.node("block", statements=[]))

                def save():
                    return e.node("save_bytes", buffer=buffer, path=e.read(destination))

                array = e.node("array", name="one", ty="i32", elements=[e.integer(0)])
                invalid_index = e.node("discard", value=e.node("load_element", array=array, index=e.read(mode)))
                body = e.node("block", statements=[
                    buffer, marker, when(5, save()), e.node("discard", value=folded),
                    when(2, e.node("byte_buffer", name="blocked", source=e.read(absent))),
                    when(3, array, invalid_index), when(4, save()),
                ])
                result = e.node("if_value", returns="i32", condition=condition(1),
                                when_true=e.integer(1), when_false=e.integer(0))
                entry = e.node("function", name="write_then_validate", params=[source, destination, absent, mode],
                               returns="i32", body=body, result=result)
                e.requests.append(dict(op="set_entry", entry=entry))
                e.commit(binary, graph)
                reply, receipt = call(binary, graph, "build", dict(output="immediate"))
                self.assertFalse(reply["isError"], receipt)
                policy = dict(kind="requirement", statement="Publish the output only at successful exit",
                              retained=True, targets=[entry], publish_output_on_success=destination)
                example = dict(kind="requirement", statement="A later failure leaves the older file",
                               retained=True, targets=[entry], inputs=["in","out","absent",1], exit_code=1,
                               files=dict(setup={"in":payload.decode(),"out":"old"}, expect={"out":"old"}))
                edits = [dict(op="insert", node=rule) for rule in (policy, example)]
                reply, receipt = call(binary, graph, "deliver", dict(revision=1, output="scoped", edits=edits))
                self.assertFalse(reply["isError"], receipt)
                self.assertEqual(len(receipt["verified_requirements"]), 1)

                (root / "in").write_bytes(payload)

                def invoke(name, flag):
                    return subprocess.run([root / name, "in", "out", "absent", str(flag)], cwd=root,
                                          capture_output=True, timeout=10)

                path = root / "out"
                for program, flag, code, contents in (
                    ("immediate", 1, 1, payload),
                    ("scoped", 0, 0, payload),
                    ("scoped", 1, 1, b"old"),
                    ("scoped", 2, 74, b"old"),
                    ("scoped", 3, 65, b"old"),
                    ("scoped", 4, 0, b"B"),
                    ("scoped", 5, 0, payload),
                ):
                    with self.subTest(program=program, flag=flag):
                        path.write_bytes(b"old")
                        observed = invoke(program, flag)
                        self.assertEqual((observed.returncode, observed.stdout, observed.stderr),
                                         (code, b"", b""))
                        self.assertEqual(path.read_bytes(), contents)
                        self.assertEqual(list(root.glob(".mizume-output.*")), [])
                path.unlink()
                path.mkdir()
                self.assertEqual(invoke("scoped", 0).returncode, 74)
                self.assertTrue(path.is_dir())
                self.assertEqual(list(root.glob(".mizume-output.*")), [])

    def test_entry_output_guard_distinguishes_fold_routes_from_notices(self):
        binary = regression_binary()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            graph = root / "program.spg.json"
            e = GraphEdits()
            source, destination = [
                e.node("parameter", name=name, ty="path") for name in ("source", "destination")
            ]
            state, byte = e.parameters(("state", "byte"))
            fold = e.node("fold_file", path=e.read(source), initial=e.integer(0), state=state,
                          byte=byte, update=e.read(state), max_buffer_bytes=8, output=dict(
                              path=e.read(destination), stdout_on_dash=True, max_bytes=64,
                              on_byte=[dict(value=e.read(byte))]))
            route = e.function("route", [source, destination], fold)

            incoming, result = [
                e.node("parameter", name=name, ty="path") for name in ("incoming", "result")
            ]
            buffer = e.node("byte_buffer", name="contents")
            selected = e.integer(0)
            body = e.node("block", statements=[
                buffer,
                e.node("append_text", buffer=buffer, text="saved"),
                e.node("save_bytes", buffer=buffer, path=e.read(result)),
                e.node("write_stream", buffer=buffer, stream="stdout"),
            ])
            entry = e.node("function", name="program", params=[incoming, result],
                           body=body, result=selected, returns="i32")
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("requirement", retained=True, targets=[entry],
                   statement="Publish only after the entry succeeds",
                   publish_output_on_success=result)
            e.commit(binary, graph)

            built, receipt = call(binary, graph, "build", dict(output="program"))
            self.assertFalse(built["isError"], receipt)
            observed = subprocess.run([root / "program", "input", "output"], cwd=root,
                                      capture_output=True, timeout=5)
            self.assertEqual((observed.returncode, observed.stdout, observed.stderr),
                             (0, b"saved", b""))
            self.assertEqual((root / "output").read_bytes(), b"saved")

            before = graph.read_bytes()
            snapshot = json.loads(before)
            edit = GraphEdits(snapshot["revision"], snapshot["next_id"])
            args = [edit.read(incoming), edit.read(result)]
            edit.requests.append(dict(op="replace", id=selected,
                                      node=dict(kind="call", function=route, args=args)))
            reply, rejection = call(binary, graph, "apply", dict(
                revision=snapshot["revision"], edits=edit.requests[1:]))
            self.assertTrue(reply["isError"], rejection)
            self.assertEqual(rejection["diagnostics"][0]["code"], "incompatible_output_commit")
            self.assertEqual(graph.read_bytes(), before)

    def test_staged_output_retains_bytes_across_buffer_mutation_and_cleanup(self):
        binary = regression_binary()
        cases = (("append", b"A" * 16384), ("truncate", b"AB"),
                 ("view_write", b"AC"), ("empty", b""))
        for mutation, data in cases:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                graph = root / "solution.spg.json"
                e = GraphEdits()
                source, output = [e.node("parameter", name=name, ty="path")
                                  for name in ("source", "output")]
                contents = e.node("byte_buffer", name="content", source=e.read(source))
                save = e.node("save_bytes", buffer=contents, path=e.read(output))
                steps = [contents, save]
                if mutation == "truncate":
                    steps.append(e.node("truncate_bytes", buffer=contents,
                                        length=e.node("size", value=0)))
                if mutation == "view_write":
                    view = e.node("buffer_view", buffer=contents, writable=True)
                    edit = e.node("view_write_byte", view=view, index=e.node("size", value=0),
                                  value=e.integer(ord("Z")))
                    steps.append(e.node("let", name="changed", ty="bool", value=edit))
                else:
                    steps.append(e.node("append_byte", buffer=contents, value=e.integer(ord("Z"))))
                part = e.node("function", name="snapshot", params=[source, output],
                    body=e.node("block", statements=steps), result=e.integer(0), returns="i32")
                src, dst = [e.node("parameter", name=name, ty="path") for name in ("source", "output")]
                entry = e.function("publish", [src, dst], e.node("call", function=part,
                                                                args=[e.read(src), e.read(dst)]))
                e.requests.append(dict(op="set_entry", entry=entry))
                e.node("requirement", retained=True, targets=[entry],
                       statement="Publish the data observed at the save",
                       publish_output_on_success=dst, inputs=["input", "output"], exit_code=0,
                       files=dict(setup={"input": ""}, expect={"output": ""}))
                e.commit(binary, graph)
                loaded, outcome = call(binary, graph, "deliver", dict(revision=1, edits=[], output="program"))
                self.assertFalse(loaded["isError"], outcome)
                (root / "input").write_bytes(data)
                execution = subprocess.run([root / "program", "input", "output"], cwd=root,
                                            capture_output=True, timeout=5)
                self.assertEqual(execution.returncode, 0, execution)
                self.assertEqual((root / "output").read_bytes(), data)

    def test_append_view_uses_a_snapshot_of_self_and_keeps_a_staged_save(self):
        binary = regression_binary()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "append.spg.json"
            e = GraphEdits()
            source, destination = [e.node("parameter", name=name, ty="path")
                                   for name in ("source", "destination")]
            buffer = e.node("byte_buffer", name="contents", source=e.read(source))
            saved = e.node("save_bytes", buffer=buffer, path=e.read(destination))
            owned = e.node("buffer_view", buffer=buffer)
            tail = e.node("view_slice", view=owned, start=e.node("size", value=16382),
                          end=e.node("size", value=16384))
            copied = e.node("append_view", buffer=buffer, view=tail)
            empty = e.node("append_view", buffer=buffer, view=e.node("byte_view_literal", bytes=[]))
            external = e.node("append_view", buffer=buffer,
                              view=e.node("byte_view_literal", bytes=[0, 255]))
            written = e.node("write_stream", buffer=buffer, stream="stdout")
            entry = e.node("function", name="publish", params=[source, destination], returns="i32",
                           body=e.node("block", statements=[buffer, saved, copied, empty, external, written]),
                           result=e.integer(0))
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("requirement", statement="Publish the requested saved prefix only on success",
                   targets=[entry], retained=True, publish_output_on_success=destination)
            e.commit(binary, graph)
            reply, report = call(binary, graph, "build", dict(output="program"))
            self.assertFalse(reply["isError"], report)

            data = b"A" * 16382 + b"YZ"
            (root / "input").write_bytes(data)
            outcome = subprocess.run([root / "program", "input", "output"], cwd=root,
                                     capture_output=True, timeout=5)
            self.assertEqual((outcome.returncode, outcome.stdout, outcome.stderr), (0, data + b"YZ\0\xff", b""))
            output = root / "output"
            self.assertEqual(output.read_bytes(), data)

            previous = output.stat().st_ino
            (root / "input").write_bytes(b"A" * (8 * 1024 * 1024))
            outcome = subprocess.run([root / "program", "input", "output"], cwd=root,
                                     capture_output=True, timeout=5)
            self.assertEqual((outcome.returncode, outcome.stdout), (65, b""))
            self.assertEqual((output.stat().st_ino, output.read_bytes()), (previous, data))

            original = graph.read_bytes()
            edit = dict(op="replace", id=owned, node=dict(kind="buffer_view", buffer=buffer, writable=True))
            reply, rejected = call(binary, graph, "apply", dict(revision=1, edits=[edit]))
            self.assertTrue(reply["isError"], rejected)
            self.assertEqual(graph.read_bytes(), original)

    def test_reserved_output_is_invisible_to_later_reads_until_exit(self):
        binary = regression_binary()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph = root / "solution.spg.json"
            e = GraphEdits()
            output = e.node("parameter", name="output", ty="path")
            pending = e.node("byte_buffer", name="pending")
            snapshot = e.node("byte_buffer", name="snapshot", source=e.read(output))
            body = e.node("block", statements=[
                pending,
                e.node("append_byte", buffer=pending, value=e.integer(ord("A"))),
                e.node("save_bytes", buffer=pending, path=e.read(output)),
                snapshot,
                e.node("append_byte", buffer=snapshot, value=e.integer(ord("X"))),
                e.node("save_bytes", buffer=snapshot, path=e.read(output)),
            ])
            entry = e.node("function", name="publish", params=[output], body=body,
                           result=e.integer(0), returns="i32")
            e.requests.append(dict(op="set_entry", entry=entry))
            e.node("requirement", retained=True, targets=[entry],
                   statement="The successful write stays invisible until exit",
                   publish_output_on_success=output, inputs=["out"], exit_code=0,
                   files=dict(setup={"out": "keep"}, expect={"out": "keepX"}))
            e.commit(binary, graph)
            reply, evidence = call(binary, graph, "deliver", dict(revision=1, edits=[], output="program"))
            self.assertFalse(reply["isError"], evidence)
            self.assertFalse((root / "out").exists())
            run = subprocess.run([root / "program", "out"], cwd=root, capture_output=True, timeout=5)
            self.assertEqual(run.returncode, 74, run)
            self.assertFalse((root / "out").exists())

    def test_returning_io_error_with_a_partial_file_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, exe = root / "copy.c", root / "copy"
            src.write_text("""
#include <stdio.h>
int main(int argc, char **argv) {
    if (argc != 3) return 64;
    FILE *out = fopen(argv[2], "wb");
    if (!out) return 74;
    int wrote = fputs("abcdefgh", out) >= 0;
    int closed = fclose(out) == 0;
    return wrote && closed ? 0 : 74;
}
""")
            subprocess.run(["clang", "-std=c17", src, "-o", exe], check=True)
            case = file_cli.Case("eight", b"input")
            workload = [(case, case.outcome(b"abcdefgh"))]
            probe = file_cli.output_write_probe(exe, root, workload, ("input", "output"))
            self.assertFalse(file_report.checked_output_write_probe(probe, workload)["passed"])
            self.assertEqual([row["exit"] for row in probe["cases"]], [0, 74, 0, 74])
            self.assertEqual([row["passed"] for row in probe["cases"]], [True, False, True, False])
            self.assertEqual([row["observed_output_bytes"] for row in probe["cases"]], [8, 4, 8, 4])
