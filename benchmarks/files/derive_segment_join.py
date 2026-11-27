"""Ask whether a sequential byte update carries enough information to derive its join."""

import argparse
import ctypes
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from random import Random
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility import crc32c_adoption
from benchmarks.compatibility.crc32c_table_proof import bitwise_step, lookup_step, low_byte, ok, signed
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.native.native_process import measured


MASK = 0xffffffff
GRAIN = 256 * 1024
CAPACITY = 1024 * 1024
LARGE = 8 * CAPACITY
HIDDEN_STATE = 0x71234567
HIDDEN_BYTE = 173


def wrapping_sum(edit, *, conditional):
    state, byte = edit.parameters(("state", "byte"))
    entry = edit.node("let", name="total", ty="i32", value=edit.binary("add", edit.read(state), edit.read(byte)))
    body = [entry]
    if conditional:
        same_state = edit.binary("equal", edit.read(state), edit.integer(HIDDEN_STATE))
        same_byte = edit.binary("equal", edit.read(byte), edit.integer(HIDDEN_BYTE))
        choose = edit.binary("and", same_state, same_byte)
        twisted = edit.binary("bit_xor", edit.read(entry), edit.integer(1))
        alter = edit.node("set", binding=entry, value=twisted)
        body.append(edit.node("if", condition=choose, then_block=edit.node("block", statements=[alter]),
                              else_block=edit.node("block", statements=[])))
    name = "perturbed_sum" if conditional else "sum_byte"
    return edit.node("function", name=name, params=[state, byte], returns="i32",
                     body=edit.node("block", statements=body), result=edit.read(entry))


def setup(binary, graph):
    edit = GraphEdits()
    original = dict(checksum=bitwise_step(edit), sum=wrapping_sum(edit, conditional=False),
                    perturbed=wrapping_sum(edit, conditional=True),
                    changed_table=lookup_step(edit, "changed_table", corrupt_at=113)[0])
    functions = list(original.values())
    public = {}
    for name, step in original.items():
        state, byte = edit.parameters(("state", "byte"))
        anchor = edit.node("call", function=step, args=[edit.read(state), low_byte(edit, edit.read(byte))])
        boundary = edit.function(name + "_update", [state, byte], anchor)
        edit.node("c_export", symbol="observe_" + name, function=boundary,
                  signature=dict(params=["u32", "u32"], returns="u32"))
        functions.append(boundary)
        public[name] = (boundary, anchor)
    chunk, *_ = edit.byte_fold("crc32c_walk", public["checksum"][0])
    functions.append(chunk)
    edit.node("c_export", symbol="walk", function=chunk,
              signature=dict(params=["u32", "const_u8_bytes"], returns="u32"))
    edit.node("module", name="stream", functions=functions,
              exports=[chunk, *(boundary for boundary, _ in public.values())])
    edit.commit(binary, graph)
    git(graph.parent, "init", "--quiet")
    git(graph.parent, "add", graph.name)
    git(graph.parent, "commit", "--quiet", "-m", "Approve sequential rolling functions")
    baseline = git(graph.parent, "rev-parse", "HEAD").stdout.strip()
    native_name = library_name("original")
    ok(binary, graph, "build", dict(artifact="dylib", output=native_name))
    ok(binary, graph, "build", dict(artifact="object", output="original.o"))
    return baseline, public, ctypes.CDLL(str(graph.with_name(native_name)))


def lookup_input(edit, byte, terms):
    return edit.node("i32_table", index=low_byte(edit, edit.read(byte)),
                     values=[signed(term) for term in terms], default=0)


def original_at_zero(edit, byte, step):
    return edit.node("call", function=step, args=[edit.integer(0), edit.read(byte)])


def expanded_factor(edit, name, columns, table):
    state, byte = edit.parameters(("state", "byte"))
    combined = lookup_input(edit, byte, table)
    for bit, coefficient in enumerate(columns):
        shifted = edit.binary("logical_shift_right", edit.read(state), edit.integer(bit))
        isolated = edit.binary("multiply", shifted, edit.integer(-2**31))
        flag = edit.binary("logical_shift_right", isolated, edit.integer(31))
        contribution = edit.binary("multiply", flag, edit.integer(signed(coefficient)))
        combined = edit.binary("bit_xor", combined, contribution)
    return edit.function(name + "_linear_factor", [state, byte], combined)


def lookup_factor(edit, name, table):
    state, byte = edit.parameters(("state", "byte"))
    selector = edit.binary("bit_xor", edit.read(state), edit.read(byte))
    selected = edit.node("i32_table", index=low_byte(edit, selector), default=0,
                         values=[signed(value) for value in table])
    upper = edit.binary("logical_shift_right", edit.read(state), edit.integer(8))
    combined = edit.binary("bit_xor", upper, selected)
    return edit.function(name + "_lookup_factor", [state, byte], combined)


def additive_factor(edit, name, step):
    state, byte = edit.parameters(("state", "byte"))
    combined = edit.binary("add", edit.read(state), original_at_zero(edit, byte, step))
    return edit.function(name + "_additive_factor", [state, byte], combined)


def verify_candidate(binary, graph, baseline, boundary, anchor, build):
    saved = graph.read_bytes()
    snapshot = json.loads(saved)
    edit = GraphEdits(snapshot["revision"], snapshot["next_id"])
    result = build(edit)
    old = snapshot["nodes"][str(anchor)]
    module_id, module = next((int(identifier), node) for identifier, node in snapshot["nodes"].items()
                             if node["kind"] == "module" and boundary in node["functions"])
    edit.requests.append(dict(op="replace", id=module_id,
                              node=dict(module, functions=[*module["functions"], result])))
    edit.requests.append(dict(op="replace", id=anchor, node=dict(old, function=result)))
    start = monotonic()
    try:
        edit.commit(binary, graph)
        proof = ok(binary, graph, "review",
                   dict(base_commit=baseline, section="equivalence", target=boundary))["equivalence"]
    finally:
        if graph.read_bytes() != saved:
            graph.write_bytes(saved)
    return dict(proof=proof, seconds=monotonic() - start)


def affine_table(table):
    tested = 0
    for left in range(256):
        for right in range(256):
            tested += 1
            expected = table[left] ^ table[right] ^ table[0]
            if table[left ^ right] != expected:
                return dict(tested=tested, witness=[left, right],
                            actual=table[left ^ right], expected=expected)
    return dict(tested=tested)


def derive(binary, graph, baseline, public, original):
    proven = {}
    nodes = json.loads(graph.read_bytes())["nodes"]
    for name, (boundary, anchor) in public.items():
        compute = getattr(original, "observe_" + name)
        compute.argtypes, compute.restype = (ctypes.c_uint32, ctypes.c_uint32), ctypes.c_uint32
        step = nodes[str(anchor)]["function"]
        evidence = {}
        proven[name] = evidence
        additive = verify_candidate(binary, graph, baseline, boundary, anchor,
                                    lambda edit: additive_factor(edit, name, step))
        evidence["add_mod_32"] = additive
        evidence["proved"] = ["add_mod_32"] if additive["proof"]["status"] == "equivalent" else []
        if evidence["proved"]:
            continue
        table = [compute(seed, 0) for seed in range(256)]
        lookup = verify_candidate(binary, graph, baseline, boundary, anchor,
                                  lambda edit: lookup_factor(edit, name, table))
        evidence["lookup_step"] = lookup
        if lookup["proof"]["status"] == "equivalent":
            affine = affine_table(table)
            evidence["affinity"] = affine
            if "witness" not in affine:
                evidence["proved"].append("linear_xor_32")
                columns = [(table[(1 << bit) & 255] ^ table[0]) ^ ((1 << bit) >> 8)
                           for bit in range(32)]
                assert columns == [compute(1 << bit, 0) ^ table[0] for bit in range(32)]
                evidence["columns"] = columns
        if name == "checksum":
            terms = [compute(0, byte) for byte in range(256)]
            native_columns = [compute(1 << bit, 0) ^ terms[0] for bit in range(32)]
            evidence["fully_materialized_candidate"] = verify_candidate(
                binary, graph, baseline, boundary, anchor,
                lambda edit: expanded_factor(edit, name, native_columns, terms))
    assert proven["checksum"]["proved"] == ["linear_xor_32"], proven["checksum"]
    assert proven["sum"]["proved"] == ["add_mod_32"], proven["sum"]
    assert proven["perturbed"]["add_mod_32"]["proof"]["status"] == "different", proven["perturbed"]
    assert proven["perturbed"]["lookup_step"]["proof"]["status"] == "different", proven["perturbed"]
    assert not proven["changed_table"]["proved"] and "witness" in proven["changed_table"]["affinity"]
    return proven


def apply_matrix(columns, vector):
    total = 0
    for index, column in enumerate(columns):
        if (vector >> index) & 1:
            total ^= column
    return total


def advance(columns, state, count):
    while count:
        if count & 1:
            state = apply_matrix(columns, state)
        count >>= 1
        if count:
            columns = [apply_matrix(columns, column) for column in columns]
    return state


def probe_joins(columns):
    rng = Random(3491952)
    mismatches_when_swapped = 0
    pairs = [(b"", b""), (b"1234", b"56789"), (b"", b"left"), (b"right", b"")]
    pairs.extend((rng.randbytes(rng.randrange(4097)), rng.randbytes(rng.randrange(4097))) for _ in range(96))
    for left, right in pairs:
        seed = rng.getrandbits(32)
        initial = crc32c_adoption.checksum(seed, left)
        suffix = crc32c_adoption.checksum(0, right)
        actual = advance(columns, initial, len(right)) ^ suffix
        expected = crc32c_adoption.checksum(seed, left + right)
        assert actual == expected, (len(left), len(right), seed)
        reversed_order = advance(columns, crc32c_adoption.checksum(seed, right), len(left))
        reversed_order ^= crc32c_adoption.checksum(0, left)
        mismatches_when_swapped += reversed_order != actual
        sum_value = (seed + sum(left) + sum(right)) & MASK
        assert sum_value == (seed + sum(left + right)) & MASK
    return dict(ordered_pairs=len(pairs), changed_when_swapped=mismatches_when_swapped)


def performance(root, columns, repeats):
    header = root / "derived.h"
    entries = ", ".join(f"0x{word:08x}u" for word in columns)
    header.write_text(f"static const uint32_t byte_advance[32] = {{{entries}}};\n", encoding="utf-8")
    executable = root / "join"
    run(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread", "-I", root,
         Path(__file__).with_suffix(".c"), root / "original.o", "-o", executable], check=True, timeout=15)
    payload = Random(3491952).randbytes(LARGE)
    expected = crc32c_adoption.checksum(0x98765432, payload)
    incoming = root / "payload"
    outgoing = root / "result"
    observations = {mode: [] for mode in ("one", "four")}
    boundaries = (b"", b"x", payload[:2 * GRAIN-1], payload[:2 * GRAIN],
                  payload[:2 * GRAIN+1], payload[:CAPACITY+17])
    for data in boundaries:
        incoming.write_bytes(data)
        oracle = crc32c_adoption.checksum(0x98765432, data)
        for mode in observations:
            completed = run([executable, mode, incoming, str(CAPACITY), str(GRAIN)], capture_output=True, timeout=10)
            assert completed.returncode == 0 and int(completed.stdout) == oracle, (len(data), mode)
    incoming.write_bytes(payload)
    for repeat in range(repeats):
        order = tuple(observations) if repeat % 2 == 0 else tuple(reversed(observations))
        for mode in order:
            with outgoing.open("wb") as output:
                status, use = measured([executable, mode, incoming, str(CAPACITY), str(GRAIN)], stdout=output)
            assert status == 0 and int(outgoing.read_text()) == expected, (mode, status)
            observations[mode].append(use)
    return dict(bytes=LARGE, cap_bytes=CAPACITY, grain_bytes=GRAIN, crc32c=expected,
                partition_edge_cases=len(boundaries), medians_ms={mode:median(row["wall_ns"] for row in rows) / 1e6
                                                  for mode, rows in observations.items()},
                observations=observations, executable_sha256=sha256(executable.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=7)
    parser.add_argument("--proof-only", action="store_true")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-segment-join-") as temporary:
        root = Path(temporary).resolve()
        graph = root / "join.spg.json"
        binary = args.binary.resolve()
        baseline, public, library = setup(binary, graph)
        evidence = derive(binary, graph, baseline, public, library)
        columns = evidence["checksum"]["columns"]
        result = dict(platform=system(), machine=machine(), laws=evidence,
                      independent_joins=probe_joins(columns))
        if not args.proof_only:
            result["native"] = performance(root, columns, args.repetitions)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
