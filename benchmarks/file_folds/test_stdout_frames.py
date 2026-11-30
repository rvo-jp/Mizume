"""Check response boundaries and a client that keeps the input pipe open."""

from pathlib import Path
from select import select
from socket import SHUT_WR, socketpair
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class StdoutFrameTests(unittest.TestCase):
    def test_sends_complete_replies_before_eof_and_rejects_partial_replies(self):
        compiler = regression_binary()
        with TemporaryDirectory() as directory:
            project = Path(directory).resolve() / "replies.spg.json"
            edits = GraphEdits()
            path = edits.node("parameter", name="source", ty="path")
            state = edits.node("parameter", name="state", ty="i32")
            row = edits.node("parameter", name="row", ty="byte_view")
            status = edits.node("let", name="status", ty="i32", value=edits.integer(0))
            leading = edits.node("view_byte", view=edits.read(row),
                                 index=edits.node("size", value=0))
            render = [
                dict(kind="literal", bytes=list(b"ok:")),
                dict(kind="view", value=edits.read(row)),
                dict(kind="literal", bytes=[10],
                     when=edits.binary("equal", leading, edits.integer(ord("!")))),
            ]
            visit = edits.node(
                "fold_file", path=edits.read(path), state=state, initial=edits.integer(0),
                update=edits.read(state), status=status, max_buffer_bytes=3, stdin_max_bytes=256,
                line=dict(binding=row, max_bytes=32),
                output=dict(stdout=True, max_bytes=128, stdout_frame_max_bytes=7,
                            keep_line=edits.node("bool", value=True), line_parts=render),
            )
            body = edits.node("block", statements=[status, edits.node("discard", value=visit)])
            entry = edits.node("function", name="exchange", params=[path], returns="i32",
                               body=body, result=edits.read(status))
            edits.requests.append(dict(op="set_entry", entry=entry))
            cases = (
                ("abc\n", 0),
                ("abc\nabcd\n", 65),  # The second response fits only when omitting its final LF.
                ("abc\n!\n", 65),
                ("abc\nabc", 65),
            )
            for requests, exit_code in cases:
                edits.node("requirement", statement="Publish only the complete reply for each accepted frame",
                           targets=[entry], retained=True, argv=["-"], exit_code=exit_code,
                           streams=dict(stdin=requests, stdout="ok:abc\n", stderr=""))
            edits.commit(compiler, project)
            reply, result = call(compiler, project, "deliver", dict(
                revision=1, edits=[], output="exchange", receipt="summary",
            ))
            self.assertFalse(reply["isError"], result)
            self.assertEqual(result["verified_requirements_count"], len(cases))

            binary = project.parent / "exchange"
            with Popen([binary, "-"], stdin=PIPE, stdout=PIPE, stderr=PIPE, bufsize=0) as process:
                try:
                    process.stdin.write(b"ab")
                    self.assertFalse(select([process.stdout], [], [], 0.1)[0])
                    for request, expected in ((b"c\n", b"ok:abc\n"), (b"xy\n", b"ok:xy\n")):
                        process.stdin.write(request)
                        deadline = monotonic() + 5
                        response = bytearray()
                        while len(response) < len(expected):
                            ready, _, _ = select([process.stdout], [], [], max(0, deadline - monotonic()))
                            self.assertTrue(ready, "no response before sending EOF")
                            chunk = process.stdout.read(len(expected) - len(response))
                            self.assertTrue(chunk, "process exited before completing a response")
                            response.extend(chunk)
                        self.assertEqual(response, expected)
                    process.stdin.close()
                    self.assertEqual(process.wait(timeout=5), 0, process.stderr.read())
                    self.assertEqual(process.stdout.read(), b"")
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
            input_socket, peer = socketpair()
            with input_socket, peer:
                peer.sendall(b"abc\n")
                peer.shutdown(SHUT_WR)
                result = run(["/bin/sh", "-c", 'exec "$1" - 1>&-',
                              "closed-stdout", binary],
                             stdin=input_socket, stderr=PIPE, timeout=5)
                self.assertEqual(result.returncode, 74, result.stderr)
                input_socket.close()
                peer.settimeout(5)
                try:
                    response = peer.recv(32)
                except ConnectionResetError:
                    response = b""
                self.assertEqual(response, b"")
