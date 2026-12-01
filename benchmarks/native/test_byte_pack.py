"""Check an experimental packed header's whole-span and aliasing semantics."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.native.test_byte_view import MMAP_OPTIONS
from benchmarks.support import GraphEdits, call, regression_binary, run


class BytePackTests(unittest.TestCase):
    def test_rejects_invalid_layouts_and_keeps_output_on_out_of_range_values(self):
        binary = regression_binary()
        edits = GraphEdits()
        node = edits.node
        incoming = node("parameter", name="incoming", ty="byte_view")
        output = node("parameter", name="output", ty="byte_output")
        small = node("parameter", name="small", ty="size")
        large = node("parameter", name="large", ty="size")
        original = node("view_word", view=edits.read(incoming), index=node("size", value=0),
                        format="u32_le", on_short=0)
        field_bits = node("size_from_u32", value=original)
        template = [165] * 13
        fields = [
            dict(offset=1, format="u16_be", value=edits.read(small)),
            dict(offset=4, format="u32_le", value=field_bits),
            dict(offset=9, format="u32_be", value=edits.read(large)),
        ]
        form = dict(kind="pack_bytes", output=edits.read(output), template=template, fields=fields)
        packed = node(**form)
        result = node("if_value", returns="i32", condition=packed, when_true=edits.integer(0),
                      when_false=edits.integer(65))
        encode = edits.function("encode_header", [incoming, output, small, large], result)
        node("c_export", function=encode, symbol="encode_header", signature={
            "params": ["const_u8_bytes", "mutable_u8_bytes", "size", "size"], "returns": "i32",
        })
        node("module", name="header", functions=[encode], exports=[encode])

        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            graph = directory / "header.spg.json"
            edits.commit(binary, graph)
            before = graph.read_bytes()
            for bad_offset in (2, 10, 0xffffffff):
                bad = dict(form, fields=[*fields[:2], dict(fields[2], offset=bad_offset)])
                reply, evidence = call(binary, graph, "apply", dict(revision=1,
                    edits=[dict(op="replace", id=packed, node=bad)]))
                self.assertTrue(reply["isError"], evidence)
                self.assertIn("invalid_byte_pack_layout", {row["code"] for row in evidence["diagnostics"]})
                self.assertEqual(graph.read_bytes(), before)

            for name, artifact in (("header.h", "c_header"), ("header.o", "object")):
                reply, evidence = call(binary, graph, "build", dict(artifact=artifact, output=name))
                self.assertFalse(reply["isError"], evidence)
            source = directory / "client.c"
            source.write_text("""
#include "header.h"
#include <assert.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

int main(void) {
    const uint8_t incoming[] = {0x12, 0x34, 0x56, 0x78};
    uint8_t output[14];
    memset(output, 0xcc, sizeof(output));
    memcpy(output + 1, incoming, sizeof(incoming));
    uint8_t saved[14];
    memcpy(saved, output, sizeof(output));
    assert(encode_header(incoming, 4, output + 1, 13, 1, 0x100000000ull) == 65);
    assert(encode_header(incoming, 4, output + 1, 13, 0x10000, 1) == 65);
    assert(encode_header(incoming, 4, output + 1, 12, 1, 1) == 65);
    assert(encode_header(incoming, 4, NULL, 0, 1, 1) == 65);
    assert(memcmp(output, saved, sizeof(output)) == 0);
    assert(encode_header(output + 1, 4, output + 1, 13, 0xffff, 0x89abcdefu) == 0);
    const uint8_t expected[] = {
        0xcc, 165, 0xff, 0xff, 165, 0x12, 0x34, 0x56, 0x78, 165, 0x89, 0xab, 0xcd, 0xef
    };
    assert(memcmp(output, expected, sizeof(output)) == 0);

    const size_t page = (size_t)sysconf(_SC_PAGESIZE);
    uint8_t *pages = mmap(NULL, 2 * page, PROT_READ | PROT_WRITE, MIZUME_TEST_MAP_FLAGS, -1, 0);
    assert(pages != MAP_FAILED && mprotect(pages + page, page, PROT_NONE) == 0);
    uint8_t *boundary = pages + page - 13;
    assert(encode_header(incoming, 4, boundary, 13, 0xffff, 0x89abcdefu) == 0);
    assert(memcmp(boundary, expected + 1, 13) == 0);
    assert(encode_header(incoming, 4, boundary, 12, 0, 0) == 65);
    assert(memcmp(boundary, expected + 1, 13) == 0);
    return munmap(pages, 2 * page);
}
""")
            for command in (["clang", "-std=c17", *MMAP_OPTIONS, "-O2", "-Wall", "-Werror",
                             source, "header.o", "-o", "client"], [directory / "client"]):
                status, _, error, _ = run(command, directory, 30)
                self.assertEqual(status, 0, error)
