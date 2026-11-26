"""Build and change a native comparison primitive using only SPG operations."""

import argparse
import ctypes
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import platform
import random
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import library_name
from benchmarks.qoi.qoi_parameter_migration import command
from benchmarks.recovery.literal_repair_replay import call


CANONICAL = ROOT / "src/native/returns/fixture_difference.spg.json"
ENTRY = "first_fixture_difference"
PREFIX = f"{ENTRY}_prefix"
EQUAL = 2**64 - 1
BLOCK = 4096
CPP = r"""
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstring>

extern "C" std::size_t first_fixture_difference(const std::uint8_t *actual, std::size_t na,
                                               const std::uint8_t *expected, std::size_t ne) {
    const auto common = std::min(na, ne);
    if (common && std::memcmp(actual, expected, common) != 0) {
#ifdef BENCH_COMPARE_BISECTION
        if (actual[0] != expected[0]) return 0;
        std::size_t low = 0, high = common;
        while (high - low > 1) {
            const auto half = (high - low) >> 1;
            if (std::memcmp(actual + low, expected + low, half) == 0) low += half;
            else high = low + half;
        }
        return low;
#else
        std::size_t i = 0;
#ifdef BENCH_COMPARE_BLOCKS
        while (common - i >= BENCH_COMPARE_BLOCKS &&
               std::memcmp(actual + i, expected + i, BENCH_COMPARE_BLOCKS) == 0) {
            i += BENCH_COMPARE_BLOCKS;
        }
#endif
        for (; i < common; ++i) if (actual[i] != expected[i]) return i;
#endif
    }
    return na == ne ? SIZE_MAX : common;
}
"""
RUST = r"""
unsafe fn view<'a>(pointer: *const u8, length: usize) -> &'a [u8] {
    if length == 0 { &[] } else { unsafe { std::slice::from_raw_parts(pointer, length) } }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn first_fixture_difference(
    actual: *const u8, na: usize, expected: *const u8, ne: usize,
) -> usize {
    let actual = unsafe { view(actual, na) };
    let expected = unsafe { view(expected, ne) };
    let common = na.min(ne);
    if actual[..common] != expected[..common] {
        if cfg!(bench_compare_bisection) {
            if actual[0] != expected[0] { return 0; }
            let (mut low, mut high) = (0, common);
            while high - low > 1 {
                let middle = low + ((high - low) >> 1);
                if actual[low..middle] == expected[low..middle] { low = middle; }
                else { high = middle; }
            }
            return low;
        }
        let mut start = 0;
        if cfg!(bench_compare_blocks) {
            const BLOCK: usize = 4096;
            while common - start >= BLOCK &&
                actual[start..start+BLOCK] == expected[start..start+BLOCK] {
                start += BLOCK;
            }
        }
        return start + actual[start..common].iter().zip(&expected[start..common])
            .position(|(actual, expected)| actual != expected).unwrap();
    }
    if na == ne { usize::MAX } else { common }
}
"""
NATIVE_TIMING = r"""
#define _POSIX_C_SOURCE 200809L
#include <dlfcn.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
typedef size_t (*compare)(const uint8_t *, size_t, const uint8_t *, size_t);

int main(int argc, char **argv) {
    if (argc != 5) return 1;
    void *library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!library) return 2;
    compare function = (compare)dlsym(library, "first_fixture_difference");
    if (!function) return 3;
    const size_t n = strtoull(argv[2], NULL, 10);
    const size_t rounds = strtoull(argv[3], NULL, 10);
    uint8_t *actual = malloc(n);
    uint8_t *expected = malloc(n);
    if (!actual || !expected || !n) return 4;
    for (size_t i = 0; i < n; ++i) actual[i] = (uint8_t)(i * 17);
    memcpy(expected, actual, n);
    size_t wanted = SIZE_MAX;
    if (strcmp(argv[4], "first") == 0) {
        wanted = 0;
    } else if (strcmp(argv[4], "last") == 0) {
        wanted = n - 1;
    } else if (strcmp(argv[4], "equal") != 0) {
        return 5;
    }
    if (wanted != SIZE_MAX) expected[wanted] ^= 1;
    if (function(actual, n, expected, n) != wanted) return 6;
    struct timespec start, end;
    if (clock_gettime(CLOCK_MONOTONIC, &start)) return 7;
    size_t aggregate = 0;
    for (size_t i = 0; i < rounds; i++) aggregate ^= function(actual, n, expected, n);
    if (clock_gettime(CLOCK_MONOTONIC, &end)) return 8;
    if (aggregate != (rounds % 2 ? wanted : 0)) return 9;
    const double seconds = end.tv_sec - start.tv_sec + (end.tv_nsec - start.tv_nsec) * 1e-9;
    printf("%.9f\n", seconds);
    free(expected);
    free(actual);
    return 0;
}
"""


def tool(binary, project, name, **args):
    outcome, body = call(binary, project, name, args)
    if outcome["isError"]:
        raise ValueError(name, body)
    return body


def build_mizume(binary, path, name):
    image = path.with_name(library_name(name))
    tool(binary, path, "build", artifact="dylib", output=image.name)
    return image


def build_control(arm, root):
    output = root / library_name(arm)
    library_flag = "-dynamiclib" if output.suffix == ".dylib" else "-shared"
    if arm.startswith("rust"):
        source = root / f"{arm}.rs"
        source.write_text(RUST)
        flags = {"rust_block": ["--cfg=bench_compare_blocks"],
                 "rust_bisection": ["--cfg=bench_compare_bisection"]}.get(arm, [])
        command(["rustc", "--edition=2024", "--crate-type", "cdylib", "-O", *flags, source, "-o", output], root)
    else:
        source = root / f"{arm}.cpp"
        source.write_text(CPP)
        flags = {"cpp_block": [f"-DBENCH_COMPARE_BLOCKS={BLOCK}"],
                 "cpp_bisection": ["-DBENCH_COMPARE_BISECTION"]}.get(arm, [])
        command(["clang++", "-std=c++17", "-O3", library_flag, "-fPIC", *flags, source, "-o", output], root)
    return output


def load(image, symbol, prefix=False):
    function = getattr(ctypes.CDLL(str(image)), symbol)
    function.argtypes = [ctypes.c_char_p, ctypes.c_size_t] * 2 + ([ctypes.c_size_t] if prefix else [])
    function.restype = ctypes.c_size_t
    return function


def reference(actual, expected):
    for index, (left, right) in enumerate(zip(actual, expected)):
        if left != right:
            return index
    return EQUAL if len(actual) == len(expected) else min(len(actual), len(expected))


def independent_checks(cases, libraries, updated):
    exact = {arm: load(image, ENTRY) for arm, image in libraries.items()}
    exact["updated_legacy"] = load(updated, ENTRY)
    bounded = load(updated, PREFIX, prefix=True)
    prefix_cases = 0
    for actual, expected in cases:
        native_inputs = actual, len(actual), expected, len(expected)
        wanted = reference(actual, expected)
        for arm, function in exact.items():
            if function(*native_inputs) != wanted:
                raise ValueError("first difference", arm, native_inputs)
        widest = max(len(actual), len(expected))
        limits = (range(widest + 2) if widest <= 4 else
                  sorted({0, 1, BLOCK-1, BLOCK, BLOCK+1, widest-1, widest, widest+1}))
        for limit in (*limits, EQUAL):
            if bounded(*native_inputs, limit) != reference(actual[:limit], expected[:limit]):
                raise ValueError("prefix difference", native_inputs, limit)
            prefix_cases += 1
    return dict(legacy_cases=len(cases), prefix_cases=prefix_cases)


def block_boundary_cases():
    cases = []
    for length in (BLOCK-1, BLOCK, BLOCK+1, 2*BLOCK-1, 2*BLOCK, 2*BLOCK+1):
        base = bytes([0x5a]) * length
        cases.extend(((base, base), (base, base[:-1]), (base[:-1], base)))
        for index in sorted({i for i in (0, length-1, BLOCK-1, BLOCK, BLOCK+1) if i < length}):
            changed = base[:index] + b"\x00" + base[index+1:]
            cases.append((base, changed))
    return cases


def update(binary, path):
    state = json.loads(path.read_bytes())
    nodes = state["nodes"]
    export, = [node for node in nodes.values() if node.get("symbol") == ENTRY]
    function = export["function"]
    body = nodes[str(nodes[str(function)]["body"])]
    limit, = [nodes[str(id)]["value"] for id in body["statements"] if nodes[str(id)].get("name") == "limit"]
    migration = dict(op="introduce_variant", function=function, literal=limit, name="maximum_bytes",
                     variant=PREFIX, caller_modules=[],
                     retain_delegation="The unbounded entry uses the full comparison range")
    report = tool(binary, path, "apply", revision=state["revision"], edits=[migration], verify=True)
    variant = report["refactorings"][0]["variant"]
    published = dict(kind="c_export", symbol=PREFIX, function=variant,
                     signature=dict(params=[*export["signature"]["params"], "size"], returns="size"))
    tool(binary, path, "apply", revision=report["revision"], verify=True,
         edits=[dict(op="insert", node=published)])
    return dict(preserved=len(report["verified_requirements"]), edits=2)


def skip_equal_views(binary, path, blocks=False):
    state = json.loads(path.read_bytes())
    nodes = state["nodes"]
    export, = [node for node in nodes.values() if node.get("symbol") == ENTRY]
    function = nodes[str(export["function"])]
    body_id = function["body"]
    setup = nodes[str(body_id)]["statements"][:-2]
    compare = nodes[str(body_id)]["statements"][-2:]
    e = GraphEdits(state["revision"], state["next_id"])
    if blocks:
        compare = [*skip_comparison_blocks(e, nodes, function, setup), *compare]
    left, right = map(e.read, function["params"])
    equal = e.node("view_equal", left=left, right=right)
    skip = e.node("if", condition=equal, then_block=e.node("block", statements=[]),
                  else_block=e.node("block", statements=compare))
    e.requests.append(dict(op="replace", id=body_id, node=dict(kind="block", statements=[*setup, skip])))
    result = tool(binary, path, "apply", revision=state["revision"], edits=e.requests[1:], verify=True)
    return dict(preserved=len(result["verified_requirements"]), edits=len(e.requests)-1)


def skip_comparison_blocks(e, nodes, function, setup):
    def size(value):
        return e.node("size", value=value)

    bindings = {nodes[str(id)]["name"]: id for id in setup}
    at = bindings["index"]
    matched = e.node("let", name="matching_blocks", ty="bool", value=e.node("bool", value=True))
    condition = e.read(matched)
    for name in ("actual_len", "expected_len", "limit"):
        remaining = e.binary("size_subtract", e.read(bindings[name]), e.read(at))
        fits = e.binary("size_less_than", size(BLOCK-1), remaining)
        condition = e.binary("and", condition, fits)
    left, right = map(e.read, function["params"])
    equal = e.node("view_equal", left=left, right=right,
                   range=dict(left_offset=e.read(at), right_offset=e.read(at), length=size(BLOCK)))
    next_block = e.node("set", binding=at, value=e.binary("size_add", e.read(at), size(BLOCK)))
    stop = e.node("set", binding=matched, value=e.node("bool", value=False))
    choose = e.node("if", condition=equal, then_block=e.node("block", statements=[next_block]),
                    else_block=e.node("block", statements=[stop]))
    loop = e.node("while", condition=condition, body=e.node("block", statements=[choose]))
    return [matched, loop]


def bisect_difference(binary, path):
    state = json.loads(path.read_bytes())
    nodes = state["nodes"]
    export, = [node for node in nodes.values() if node.get("symbol") == ENTRY]
    function = nodes[str(export["function"])]
    existing = tool(binary, path, "nodes", subtree=function["body"], subtree_limit=128)["subtree"]
    if existing["next_after"] is not None:
        raise ValueError("the original body did not fit the explicit structural read")
    e = GraphEdits(state["revision"], state["next_id"])
    left, right = function["params"]

    def size(value):
        return e.node("size", value=str(value))

    def local(name, value):
        return e.node("let", name=name, ty="size", value=value)

    def assign(binding, value):
        return e.node("set", binding=binding, value=value)

    def branch(condition, yes, no=()):
        return e.node("if", condition=condition, then_block=e.node("block", statements=yes),
                      else_block=e.node("block", statements=no))

    def less(lhs, rhs):
        return e.binary("size_less_than", e.read(lhs), e.read(rhs))

    def equal_at(lhs, rhs, length):
        return e.node("view_equal", left=e.read(left), right=e.read(right),
                      range=dict(left_offset=lhs, right_offset=rhs, length=length))

    left_length = local("left_length", e.node("view_len", view=e.read(left)))
    right_length = local("right_length", e.node("view_len", view=e.read(right)))
    limit = local("limit", size(EQUAL))
    result = local("result", size(EQUAL))
    low = local("low", size(0))
    high = local("high", e.read(limit))
    clamp_left = branch(less(left_length, high), [assign(high, e.read(left_length))])
    clamp_right = branch(less(right_length, high), [assign(high, e.read(right_length))])

    width = e.binary("size_subtract", e.read(high), e.read(low))
    half = local("half", e.binary("size_shift_right", width, size(1)))
    middle = local("middle", e.binary("size_add", e.read(low), e.read(half)))
    equal_left_half = equal_at(e.read(low), e.read(low), e.read(half))
    select_half = branch(equal_left_half, [assign(low, e.read(middle))], [assign(high, e.read(middle))])
    distance = e.binary("size_subtract", e.read(high), e.read(low))
    split = e.node("while", condition=e.binary("size_less_than", size(1), distance),
                   body=e.node("block", statements=[half, middle, select_half]))
    equal_first_byte = e.binary("equal",
                                e.node("view_byte", view=e.read(left), index=size(0)),
                                e.node("view_byte", view=e.read(right), index=size(0)))
    search = branch(equal_first_byte, [split, assign(result, e.read(low))], [assign(result, size(0))])
    different_lengths = e.binary("or", less(high, left_length), less(high, right_length))
    report_length = branch(e.binary("and", less(high, limit), different_lengths), [assign(result, e.read(high))])
    compared = branch(equal_at(size(0), size(0), e.read(high)), [report_length], [search])
    body = dict(kind="block", statements=[left_length, right_length, limit, result, low, high,
                                         clamp_left, clamp_right, compared])
    body_id = function["body"]
    e.requests.extend([
        dict(op="replace", id=body_id, node=body),
        dict(op="replace", id=function["result"], node=dict(kind="read", binding=result)),
    ])
    for node in existing["nodes"]:
        if node["id"] != body_id:
            e.requests.append(dict(op="remove", id=node["id"]))
    changed = tool(binary, path, "apply", revision=state["revision"], edits=e.requests[1:], verify=True)
    return dict(preserved=len(changed["verified_requirements"]), edits=len(e.requests)-1)


def time_native(root, libraries):
    source = root / "time_native.c"
    source.write_text(NATIVE_TIMING)
    driver = root / "time_native"
    command(["clang", "-std=c17", "-O3", source, "-o", driver], root)
    observations = []
    rng = random.Random(0)
    for n in (64, 4096, 8 * 1024 * 1024):
        for shape in ("equal", "first", "last"):
            rounds = 100_001 if shape == "first" else min(100_001, (64 * 1024 * 1024) // n + 1)
            timings = {arm: [] for arm in libraries}
            for repetition in range(6):
                arms = list(libraries)
                rng.shuffle(arms)
                for arm in arms:
                    time = float(command([driver, libraries[arm], str(n), str(rounds), shape], root))
                    if repetition:
                        timings[arm].append(time)
            observations.append(dict(bytes=n, shape=shape, rounds=rounds, samples=timings,
                                     medians={arm: median(samples) for arm, samples in timings.items()}))
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--no-timing", action="store_true")
    parser.add_argument("--seed", type=Path, help="also build the original loop and its intermediate variants")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-bootstrap-difference-") as directory:
        root = Path(directory).resolve()
        graph = root / CANONICAL.name
        seed = (args.seed or CANONICAL).read_bytes()
        graph.write_bytes(seed)
        libraries = {}
        transformations = {}
        source_arms = ["rust_bisection", "cpp_bisection"]
        if args.seed:
            libraries["mizume"] = build_mizume(binary, graph, "original")
            source_arms += ["rust", "cpp", "rust_block", "cpp_block"]
            for label, file, apply in (
                ("optimization", "mizume_equal", skip_equal_views),
                ("blocks", "mizume_block", lambda binary, graph: skip_equal_views(binary, graph, blocks=True)),
                ("bisection", "mizume_bisection", bisect_difference),
            ):
                graph.write_bytes(seed)
                transformations[label] = apply(binary, graph)
                libraries[file] = build_mizume(binary, graph, file)
        else:
            libraries["mizume_bisection"] = build_mizume(binary, graph, "mizume_bisection")
        libraries.update({arm: build_control(arm, root) for arm in source_arms})
        edit = update(binary, graph)
        updated = build_mizume(binary, graph, "updated")
        alphabet = (0, 97, 255)
        byte_strings = [bytes(items) for length in range(5) for items in product(alphabet, repeat=length)]
        check_short = independent_checks(list(product(byte_strings, repeat=2)), libraries, updated)
        check_blocks = independent_checks(block_boundary_cases(), libraries, updated)
        result = dict(
            host=platform.platform(), processor_sha256=sha256(binary.read_bytes()).hexdigest(),
            graph_sha256=sha256(seed).hexdigest(), edit=edit, **transformations,
            correctness=check_short, block_boundaries=check_blocks,
        )
        if not args.no_timing:
            result["time"] = time_native(root, libraries)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
