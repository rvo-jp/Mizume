"""Validate a bounded streaming ZIP independently of the language's templates."""

from io import BytesIO
import json
from pathlib import Path
from struct import pack
from subprocess import PIPE, Popen, TimeoutExpired, run
from tempfile import TemporaryDirectory
import unittest
from zlib import crc32
from zipfile import ZIP_STORED, ZipFile

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call, regression_binary


COMPONENT = ROOT / "apps/zip-store/store.component.json"


def expected_zip(member, payload):
    name = member.encode("utf-8")
    flags = (1 << 11) | 8
    checksum = crc32(payload)
    header = pack("<I5H3I2H", 0x04034b50, 20, flags, 0, 0, 33, 0, 0, 0, len(name), 0)
    descriptor = pack("<4I", 0x08074b50, checksum, len(payload), len(payload))
    directory = pack("<I6H3I5H2I", 0x02014b50, 20, 20, flags, 0, 0, 33, checksum,
                     len(payload), len(payload), len(name), 0, 0, 0, 0, 0, 0) + name
    offset = len(header) + len(name) + len(payload) + len(descriptor)
    end = pack("<I4H2IH", 0x06054b50, 0, 0, 1, 1, len(directory), offset, 0)
    return header + name + payload + descriptor + directory + end


class ZipStoreTests(unittest.TestCase):
    def test_writes_names_crc_and_metadata_from_file_and_pipe(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            publish_component(regression_binary(), directory / "program.spg.json", COMPONENT,
                              max_fold_buffer_bytes=7)
            executable = directory / "zip-store"
            source, output = directory / "data", directory / "packed.zip"
            for name, payload in (
                ("a", bytes()),
                ("運行日.csv", b"PK\x07\x08\x00PK\x05\x06\xff"),
                ("a" * 128, bytes(range(256)) * 140),
            ):
                source.write_bytes(payload)
                for input_name, opts in ((source, {}), ("-", {"input": payload})):
                    with self.subTest(name=name, input=input_name):
                        result = run([executable, input_name, output, name], capture_output=True, timeout=8, **opts)
                        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""), result)
                        actual = output.read_bytes()
                        self.assertEqual(actual, expected_zip(name, payload))
                        with ZipFile(BytesIO(actual)) as archive:
                            info, = archive.infolist()
                            self.assertEqual((info.filename, info.compress_type, info.CRC),
                                             (name, ZIP_STORED, crc32(payload)))
                            self.assertEqual(archive.read(info), payload)
            for name in (".", "..", "dir/name", "dir\\name", b"\xff"):
                output.write_bytes(b"prior")
                result = run([executable, directory / "missing", output, name], capture_output=True, timeout=8)
                self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                                 (65, b"", {"error": "invalid_member_name"}))
                self.assertEqual(output.read_bytes(), b"prior")

    def test_waits_for_eof_and_rejects_overflow_from_the_last_record(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            compiler = regression_binary()
            graph = directory / "program.spg.json"
            publish_component(compiler, graph, COMPONENT)
            source = directory / "packed.zip"
            source.write_bytes(b"prior")
            argv = [directory / "zip-store", "-", source, "data"]
            with Popen(argv, stdin=PIPE, stdout=PIPE, stderr=PIPE) as child:
                child.stdin.write(b"abc")
                child.stdin.flush()
                with self.assertRaises(TimeoutExpired):
                    child.wait(timeout=0.2)
                self.assertEqual(source.read_bytes(), b"prior")
                stdout, stderr = child.communicate(timeout=8)
                self.assertEqual((child.returncode, stdout, stderr), (0, b"", b""))
            self.assertEqual(source.read_bytes(), expected_zip("data", b"abc"))

            saved = json.loads(graph.read_bytes())
            fold_id, fold = next((int(i), n) for i, n in saved["nodes"].items() if n["kind"] == "fold_file")
            tight = dict(fold, output=dict(fold["output"], max_bytes=len(expected_zip("data", b"abc"))))
            reply, report = call(compiler, graph, "apply", dict(revision=saved["revision"],
                edits=[dict(op="replace", id=fold_id, node=tight)]))
            self.assertFalse(reply["isError"], report)
            reply, report = call(compiler, graph, "build", dict(output="limited"))
            self.assertFalse(reply["isError"], report)
            for payload, accepted in ((b"abc", True), (b"abcd", False)):
                source.write_bytes(b"prior")
                result = run([directory / "limited", *argv[1:]], input=payload, capture_output=True, timeout=8)
                self.assertEqual(result.returncode, 0 if accepted else 65, result)
                self.assertEqual(source.read_bytes(), expected_zip("data", payload) if accepted else b"prior")
                if not accepted:
                    self.assertEqual(json.loads(result.stderr), {"error": "limit_reached"})
                self.assertFalse(list(directory.glob(".mizume-output.*")))
