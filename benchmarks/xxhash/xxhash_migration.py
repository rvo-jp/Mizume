"""Run an unchanged upstream XXH32 consumer with a partial or direct Mizume implementation."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path
import shutil
import tempfile

from benchmarks.migration.api_migration import GraphEdits, ROOT, submit
from benchmarks.migration.public_migration import wrap
from benchmarks.native.upstream_abi import CASES, output

UPSTREAM = CASES["xxHash"][0]
LENGTHS = (*range(34), 63, 64, 65, 255, 4096, 1048576)
OFFSETS = (0, 1, 3)
SEEDS = (0, 1, 0x80000000, 0xffffffff)
MODES = ("upstream", "migrated", "change_round", "change_avalanche")
LIB = "libxxhash.dylib"
CORE = "libmix.dylib"
SYMBOLS = {"mix_round", "mix_avalanche"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# The two mixing functions below implement the upstream xxHash library algorithm.
# xxHash Library
# Copyright (c) 2012-2020 Yann Collet
# All rights reserved.
#
# BSD 2-Clause License (https://www.opensource.org/licenses/bsd-license.php)
#
# Redistribution and use in source and binary forms, with or without modification,
# are permitted provided that the following conditions are met:
#
# * Redistributions of source code must retain the above copyright notice, this
#   list of conditions and the following disclaimer.
#
# * Redistributions in binary form must reproduce the above copyright notice, this
#   list of conditions and the following disclaimer in the documentation and/or
#   other materials provided with the distribution.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
# ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
# WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR
# ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
# (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
# LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
# ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
# (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
# SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
def mixing(e, mode):
    p1, p2, p3 = map(wrap, (0x9E3779B1, 0x85EBCA77, 0xC2B2AE3D))

    acc, word = e.parameters(("acc", "word"))
    summed = e.binary("add", e.read(acc), e.binary("multiply", e.read(word), e.integer(p2)))
    result = e.binary("multiply", e.binary("rotate_left", summed, e.integer(13)), e.integer(p1))
    if mode == "change_round":
        result = e.binary("bit_xor", result, e.integer(1))
    step = e.function("round", [acc, word], result)

    bits, = e.parameters(("bits",))
    h = e.node("let", name="hash", ty="i32", value=e.read(bits))
    statements = [h]
    for shift, factor in ((15, p2), (13, p3)):
        mixed = e.binary("bit_xor", e.read(h), e.binary("logical_shift_right", e.read(h), e.integer(shift)))
        statements.append(e.node("set", binding=h, value=e.binary("multiply", mixed, e.integer(factor))))
    final = e.binary("bit_xor", e.read(h), e.binary("logical_shift_right", e.read(h), e.integer(16)))
    if mode == "change_avalanche":
        final = e.binary("bit_xor", final, e.integer(1))
    finish = e.node("function", name="avalanche", params=[bits], body=e.node("block", statements=statements),
                    returns="i32", result=final)
    return step, finish


def direct_hash(e, step, finish, word_read):
    # All indices and loop conditions use the ABI's full length. Only the hash
    # contribution of the length is reduced modulo 2^32.
    p1, p2, p3, p4, p5 = map(wrap, (0x9E3779B1, 0x85EBCA77, 0xC2B2AE3D, 0x27D4EB2F, 0x165667B1))
    def size(value):
        return e.node("size", value=value)

    def block(statements):
        return e.node("block", statements=statements)

    def assign(binding, value):
        return e.node("set", binding=binding, value=value)

    data = e.node("parameter", name="bytes", ty="byte_view")
    offset = e.node("parameter", name="offset", ty="size")
    def byte_at(displacement):
        at = e.binary("size_add", e.read(offset), size(displacement))
        return e.node("view_byte", view=e.read(data), index=at)

    if word_read:
        # The two callers check that at least four bytes remain before invoking the helper.
        word = e.node("view_u32_le", view=e.read(data), index=e.read(offset), on_short=0)
    else:
        word = byte_at(0)
        for position in range(1, 4):
            shifted = e.binary("multiply", byte_at(position), e.integer(1 << (8 * position)))
            word = e.binary("add", word, shifted)
    little_endian = e.function("little_endian_word", [data, offset], word)

    data = e.node("parameter", name="input", ty="byte_view")
    seed, = e.parameters(("seed",))
    length = e.node("let", name="length", ty="size", value=e.node("view_len", view=e.read(data)))
    cursor = e.node("let", name="cursor", ty="size", value=size(0))
    initial = e.binary("add", e.read(seed), e.integer(p5))
    h = e.node("let", name="hash", ty="i32", value=initial)

    def remaining_at_least(n):
        remaining = e.binary("size_subtract", e.read(length), e.read(cursor))
        return e.binary("size_less_than", size(n - 1), remaining)

    def advance(n):
        return assign(cursor, e.binary("size_add", e.read(cursor), size(n)))

    def read_word():
        return e.node("call", function=little_endian, args=[e.read(data), e.read(cursor)])

    def rotate(value, bits):
        return e.binary("rotate_left", value, e.integer(bits))

    lanes = [e.node("let", name=f"v{i}", ty="i32", value=e.binary("add", e.read(seed), e.integer(wrap(delta))))
             for i, delta in enumerate((p1 + p2, p2, 0, -p1), start=1)]
    stripe = []
    for lane in lanes:
        updated = e.node("call", function=step, args=[e.read(lane), read_word()])
        stripe.extend([assign(lane, updated), advance(4)])
    stripes = e.node("while", condition=remaining_at_least(16), body=block(stripe))
    combined = rotate(e.read(lanes[0]), 1)
    for lane, rotation in zip(lanes[1:], (7, 12, 18), strict=True):
        combined = e.binary("add", combined, rotate(e.read(lane), rotation))
    large = e.node("if", condition=remaining_at_least(16),
                   then_block=block([*lanes, stripes, assign(h, combined)]), else_block=block([]))
    add_length = assign(h, e.binary("add", e.read(h), e.node("size_low_i32", value=e.read(length))))

    def tail(width, value, prime, rotation, factor):
        summed = e.binary("add", e.read(h), e.binary("multiply", value, e.integer(prime)))
        mixed = e.binary("multiply", rotate(summed, rotation), e.integer(factor))
        return e.node("while", condition=remaining_at_least(width), body=block([assign(h, mixed), advance(width)]))

    words = tail(4, read_word(), p3, 17, p4)
    last_byte = e.node("view_byte", view=e.read(data), index=e.read(cursor))
    bytes_loop = tail(1, last_byte, p5, 11, p1)
    main = e.node("function", name="XXH32", params=[data, seed], returns="i32",
                  body=block([length, cursor, h, large, add_length, words, bytes_loop]),
                  result=e.node("call", function=finish, args=[e.read(h)]))
    e.node("module", name="hash", functions=[step, finish, little_endian, main], exports=[main])
    e.node("c_export", symbol="XXH32", function=main, signature={"params":["const_bytes","u32"],"returns":"u32"})


def core(directory, binary, mode, direct=False, word_read=False):
    graph = directory / "mix.spg.json"
    e = GraphEdits()
    step, finish = mixing(e, mode)
    if direct:
        direct_hash(e, step, finish, word_read)
    else:
        e.node("module", name="mix", functions=[step, finish], exports=[step, finish])
        e.node("c_export", symbol="mix_round", function=step, arity=2)
        e.node("c_export", symbol="mix_avalanche", function=finish, arity=1)
    e.commit(binary, graph)
    lib = directory / (LIB if direct else CORE)
    submit(binary, graph, [{"op":"compile", "artifact":"dylib", "output":str(lib)}])
    symbols = set(output("nm", "-gjU", lib).splitlines())
    if symbols != ({"_XXH32"} if direct else {"_" + s for s in SYMBOLS}):
        raise ValueError("unexpected native Mizume exports")
    return {"graph_sha256": sha(graph), "nodes": len(json.loads(graph.read_bytes())["nodes"]), "library_sha256": sha(lib)}


def adapter(header):
    declarations = """#include <stdint.h>
#include <string.h>
extern int32_t mix_round(int32_t, int32_t);
extern int32_t mix_avalanche(int32_t);
static int32_t mix_bits(uint32_t value) {
    int32_t result;
    memcpy(&result, &value, sizeof result);
    return result;
}

"""
    added = len(declarations.encode())
    for name, args, call in (("round", "xxh_u32 acc, xxh_u32 input", "mix_round(mix_bits(acc), mix_bits(input))"),
                             ("avalanche", "xxh_u32 h32", "mix_avalanche(mix_bits(h32))")):
        signature = f"static xxh_u32 XXH32_{name}({args})\n"
        if header.count(signature) != 1:
            raise ValueError("pinned upstream definition not found")
        pos = header.index(signature)
        start = pos + len(signature)
        if not header.startswith("{\n", start):
            raise ValueError("expected function definition")
        end = header.index("\n}", start) + 2
        body = "{\n    return (xxh_u32)" + call + ";\n}"
        header = header[:pos] + (declarations if name == "round" else "") + signature + body + header[end:]
        added += len(body.encode())
    return header, added


def consumer_source():
    def array(items):
        return ", ".join(map(str, items))
    return """#include "xxhash.h"
#include <inttypes.h>
#include <stdio.h>
int main(void) {
    static unsigned char bytes[1048576 + 3];
    const size_t lengths[] = {LENGTHS};
    const size_t offsets[] = {OFFSETS};
    const uint32_t seeds[] = {SEEDS};
    for (size_t i = 0; i < sizeof bytes; ++i) bytes[i] = (unsigned char)(131*i + i/251);
    for (size_t l = 0; l < sizeof lengths/sizeof *lengths; ++l)
        for (size_t o = 0; o < sizeof offsets/sizeof *offsets; ++o)
            for (size_t s = 0; s < sizeof seeds/sizeof *seeds; ++s) {
                uint32_t result = XXH32(bytes + offsets[o], lengths[l], seeds[s]);
                printf("%zu %zu %" PRIu32 " %" PRIu32 "\\n", lengths[l], offsets[o], seeds[s], result);
            }
    return 0;
}
""".replace("LENGTHS", array(LENGTHS)).replace("OFFSETS", array(OFFSETS)).replace("SEEDS", array(SEEDS))


def link_original_client(directory, checkout, lib):
    src = directory / "client.c"
    client = directory / "client"
    src.write_text(consumer_source())
    output("clang", "-std=c17", "-O2", "-Werror", "-I", checkout, src, lib, "-Wl,-rpath,@loader_path", "-o", client)
    if "@rpath/" + LIB not in output("otool", "-L", client):
        raise ValueError("consumer is not linked to the expected public library")
    return client


def read_client(client):
    readings = [tuple(map(int, line.split())) for line in output(client).splitlines()]
    if ([r[:3] for r in readings] != list(itertools.product(LENGTHS, OFFSETS, SEEDS))
            or any(len(r) != 4 or not 0 <= r[3] < 2**32 for r in readings)):
        raise ValueError("incomplete input coverage or invalid hash")
    return {r[:3]: r[3] for r in readings}


def check_upstream_signature(directory, checkout):
    graph = json.loads((directory / "mix.spg.json").read_bytes())
    decl, = [node for node in graph["nodes"].values() if node["kind"] == "c_export"]
    sig = decl["signature"]
    scalars = {"i32":"int32_t", "u32":"uint32_t", "size":"size_t"}
    params = ["const void *, size_t" if p == "const_bytes" else scalars[p] for p in sig["params"]]
    pointer = scalars[sig["returns"]] + " (*)(" + ", ".join(params) + ")"
    if decl["symbol"] != "XXH32":
        raise ValueError("expected the original public symbol")
    probe = directory / "prototype.c"
    probe.write_text('#include <stdint.h>\n#include "xxhash.h"\n'
                     + f'_Static_assert(__builtin_types_compatible_p(__typeof__(&XXH32), {pointer}), "ABI");\n'
                     + '_Static_assert(!__builtin_types_compatible_p(__typeof__(&XXH32), '
                       'uint32_t (*)(const void *, uint32_t, uint32_t)), "length width");\n'
                     + '_Static_assert(!__builtin_types_compatible_p(__typeof__(&XXH32), '
                       'int32_t (*)(const void *, size_t, uint32_t)), "signed result");\n')
    output("clang", "-std=c17", "-Werror", "-fsyntax-only", "-I", checkout, probe)
    return pointer


def exercise(checkout, binary, direct=False, word_read=False):
    if output("git", "rev-parse", "HEAD", cwd=checkout) != UPSTREAM or output("git", "status", "--porcelain", cwd=checkout):
        raise ValueError("a clean xxHash checkout at the registered revision is required")
    keys = list(itertools.product(LENGTHS, OFFSETS, SEEDS))
    records, builds = {}, {}
    header = (checkout / "xxhash.h").read_text()
    patched, adapter_bytes = (None, 0) if direct else adapter(header)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for mode in MODES:
            directory = root / mode
            directory.mkdir()
            lib = directory / LIB
            if direct and mode != "upstream":
                details = core(directory, binary, mode, direct=True, word_read=word_read)
                details["upstream_compatible_type"] = check_upstream_signature(directory, checkout)
                dependencies = output("otool", "-L", lib).splitlines()[2:]
                if any("libSystem." not in line for line in dependencies):
                    raise ValueError("unexpected library dependency in the direct implementation")
            else:
                implementation = directory / "xxhash.c"
                shutil.copyfile(checkout / "xxhash.c", implementation)
                (directory / "xxhash.h").write_text(header if mode == "upstream" else patched)
                links = [] if mode == "upstream" else [directory / CORE, "-Wl,-rpath,@loader_path"]
                details = {} if mode == "upstream" else core(directory, binary, mode)
                output("clang", "-std=c17", "-O2", "-dynamiclib", implementation, *links,
                       "-Wl,-install_name,@rpath/" + LIB, "-o", lib)
            client = directory / "client"
            if mode == "upstream":
                link_original_client(directory, checkout, lib)
            else:
                shutil.copy2(root / "upstream/client", client)
                if not direct:
                    imports = set(output("nm", "-uj", lib).splitlines())
                    if not {"_" + s for s in SYMBOLS} <= imports or "@rpath/" + CORE not in output("otool", "-L", lib):
                        raise ValueError("upstream adapter did not link both Mizume entry points")
            if sha(client) != sha(root / "upstream/client"):
                raise ValueError("old consumer differs between runs")
            records[mode] = list(read_client(client).values())
            builds[mode] = {**details, "entry_library_sha256": sha(lib), "client_sha256": sha(client)}
    if records["migrated"] != records["upstream"]:
        raise ValueError("migrated hash differs from the upstream implementation")
    for i, (length, _, _) in enumerate(keys):
        value = records["upstream"][i]
        if records["change_avalanche"][i] != (value ^ 1) or (length < 16 and records["change_round"][i] != value):
            raise ValueError("consumer observations do not track the supplied mixing functions")
    if not any(length >= 16 and records["change_round"][i] != records["upstream"][i]
               for i, (length, _, _) in enumerate(keys)):
        raise ValueError("large input did not exercise the substituted block mix")
    yield {"upstream_commit": UPSTREAM, "binary_sha256": sha(binary), "adapter_added_bytes": adapter_bytes,
           **({"implementation":"word_spg" if word_read else "direct_spg"} if direct else {}),
           "clang": output("clang", "--version").splitlines()[0], "builds": builds}
    for i, (length, offset, seed) in enumerate(keys):
        yield {"length": length, "offset": offset, "seed": seed, **{m: records[m][i] for m in MODES}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--direct", action="store_true", help="compile the entire one-shot XXH32 entry from its SPG")
    parser.add_argument("--xxhash", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--word-read", action="store_true", help="use a checked contiguous read in the direct implementation")
    args = parser.parse_args()
    for row in exercise(args.xxhash.resolve(), args.binary.resolve(), args.direct or args.word_read, args.word_read):
        print(json.dumps(row))


if __name__ == "__main__":
    main()
