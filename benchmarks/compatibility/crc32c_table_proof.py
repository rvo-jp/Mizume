"""Check a CRC32C lookup table against a bitwise implementation over all scalar inputs."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility import crc32c_adoption as upstream
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.recovery.literal_repair_replay import call


WORD_MASK = 0xffffffff
POLYNOMIAL = 0x82f63b78
BROKEN_INDEX = 113


def signed(value):
    return value if value < 1 << 31 else value - (1 << 32)


def bitwise_remainder(value):
    for _ in range(8):
        value = (value >> 1) ^ (POLYNOMIAL if value & 1 else 0)
    return value


def ok(binary, graph, tool, arguments):
    envelope, result = call(binary, graph, tool, arguments)
    if envelope["isError"]:
        raise ValueError((tool, result))
    return result


def low_byte(edits, value):
    lowered = edits.binary("multiply", value, edits.integer(1 << 24))
    return edits.binary("logical_shift_right", lowered, edits.integer(24))


def initialize(edits):
    seed, octet = edits.parameters(("seed", "octet"))
    crc = edits.binary("bit_xor", edits.read(seed), edits.integer(-1))
    mixed = edits.binary("bit_xor", crc, low_byte(edits, edits.read(octet)))
    return (seed, octet), edits.node("let", name="mixed", ty="i32", value=mixed)


def bitwise_step(edits):
    params, state = initialize(edits)
    statements = [state]
    for bit in range(8):
        upper = edits.node("let", name=f"upper_{bit}", ty="i32",
                           value=edits.binary("logical_shift_right", edits.read(state), edits.integer(1)))
        reconstructed = edits.binary("multiply", edits.read(upper), edits.integer(2))
        parity = edits.binary("subtract", edits.read(state), reconstructed)
        odd = edits.binary("equal", parity, edits.integer(1))
        corrected = edits.binary("bit_xor", edits.read(upper), edits.integer(signed(POLYNOMIAL)))
        yes = edits.node("set", binding=state, value=corrected)
        no = edits.node("set", binding=state, value=edits.read(upper))
        statements.extend([upper, edits.node("if", condition=odd,
                           then_block=edits.node("block", statements=[yes]),
                           else_block=edits.node("block", statements=[no]))])
    return edits.node("function", name="bitwise_step", params=list(params), returns="i32",
                      body=edits.node("block", statements=statements),
                      result=edits.binary("bit_xor", edits.read(state), edits.integer(-1)))


def lookup_step(edits):
    params, state = initialize(edits)
    terms = [signed(bitwise_remainder(index)) for index in range(256)]
    lookup = dict(kind="i32_table", index=low_byte(edits, edits.read(state)), values=terms, default=0)
    table = edits.node(**lookup)
    high = edits.binary("logical_shift_right", edits.read(state), edits.integer(8))
    combined = edits.binary("bit_xor", high, table)
    result = edits.binary("bit_xor", combined, edits.integer(-1))
    function = edits.node("function", name="lookup_step", params=list(params), returns="i32",
                          body=edits.node("block", statements=[state]), result=result)
    return function, table, lookup


def setup(binary, graph):
    edits = GraphEdits()
    baseline = bitwise_step(edits)
    candidate, table, definition = lookup_step(edits)
    params = edits.parameters(("seed", "octet"))
    invocation = dict(kind="call", function=baseline, args=[edits.read(arg) for arg in params])
    call_id = edits.node(**invocation)
    public = edits.function("extend_byte", params, call_id)
    export = edits.node("c_export", symbol="extend_byte", function=public,
                        signature=dict(params=["u32","u32"], returns="u32"))
    edits.node("module", name="crc32c", functions=[baseline,candidate,public], exports=[public])
    for seed, octet in ((0,0), (1,0xab), (0xffffffff,0xff), (0x80000000,0x51)):
        edits.node("requirement", statement="The C entry preserves the Castagnoli checksum", retained=True,
                   targets=[export], inputs=[signed(seed),octet],
                   expected_result=signed(upstream.checksum(seed, bytes([octet]))))
    edits.commit(binary, graph)
    git(graph.parent,"init","--quiet")
    git(graph.parent,"add",graph.name)
    git(graph.parent,"commit","--quiet","-m","Approve the bitwise CRC32C step")
    approved = git(graph.parent,"rev-parse","HEAD").stdout.strip()
    return approved, public, call_id, dict(invocation,function=candidate), table, definition


def crc32c_call(library):
    function = ctypes.CDLL(str(library)).crc32c_extend
    function.argtypes = (ctypes.c_uint32,ctypes.c_void_p,ctypes.c_size_t)
    function.restype = ctypes.c_uint32
    return function


def independent_observations(candidate, original, witness):
    native = ctypes.CDLL(str(candidate)).extend_byte
    native.argtypes = (ctypes.c_uint32,ctypes.c_uint32)
    native.restype = ctypes.c_uint32
    reference = crc32c_call(original)
    count = 0
    for seed in (0,1,0x80000000,0xffffffff,0x12345678,0xfeeabc21):
        for octet in range(256):
            data = bytes([octet])
            expected = upstream.checksum(seed,data)
            if native(seed,octet) != expected or reference(seed,data,1) != expected:
                raise ValueError(("native implementations do not agree", seed, octet))
            count += 1
    seed, octet = (value & WORD_MASK for value in witness["inputs"])
    data = bytes([octet & 255])
    expected = reference(seed,data,1)
    if ((witness["baseline_result"] & WORD_MASK) != expected
            or native(seed,octet) != expected
            or (witness["candidate_result"] & WORD_MASK) == expected):
        raise ValueError(("independent upstream library did not confirm the counterexample", witness))
    return count


def trial(binary, original, graph):
    approved, public, call_id, invocation, table, definition = setup(binary, graph)
    condition = dict(op="insert", node=dict(kind="requirement", statement="Preserve every CRC32C byte extension",
        retained=True, targets=[public], preserve_result_from=approved))
    edits = [dict(op="replace",id=call_id,node=invocation), condition]
    started = monotonic()
    accepted = ok(binary, graph, "deliver", dict(revision=1, edits=edits, artifact="dylib",
                  output="approved.dylib", preserve_from=approved, receipt="summary"))
    seconds = monotonic() - started
    if accepted["verified_result_equivalence_count"] != 1 or accepted["artifact"]["status"] != "published":
        raise ValueError(("table replacement was not proved and published", accepted))
    before = graph.read_bytes()
    broken = dict(definition, values=definition["values"].copy())
    broken["values"][BROKEN_INDEX] ^= 1
    change = dict(op="replace",id=table,node=broken)
    reply, refusal = call(binary, graph, "deliver", dict(revision=2, edits=[change], artifact="dylib",
                          output="fault.dylib", diagnostics="summary"))
    item, = refusal["diagnostics"]
    witness = item["result_equivalence"]
    if (not reply["isError"] or item["code"] != "result_equivalence_failed"
            or witness["status"] != "different" or graph.read_bytes() != before
            or (graph.parent / "fault.dylib").exists()):
        raise ValueError(("a one-entry regression must be rejected by the retained proof", refusal))
    seed, octet = witness["inputs"]
    if (((seed ^ -1) ^ octet) & 255) != BROKEN_INDEX:
        raise ValueError(("counterexample did not touch the modified entry", witness))
    shadow = graph.parent / "independent-fault"
    shadow.mkdir()
    candidate = shadow / graph.name
    candidate.write_bytes(before)
    ok(binary, candidate, "apply", dict(revision=2, edits=[change]))
    saved_examples = ok(binary, candidate, "verify", {})["function_checks"]
    if len(saved_examples) != 4 or not all(case["passed"] for case in saved_examples):
        raise ValueError("the retained examples should miss this deliberately uncovered cell")

    count = independent_observations(graph.parent / "approved.dylib", original, witness)
    return dict(approved_table_entries=256, independent_observations=count,
                passing_examples_on_fault=len(saved_examples), proof_and_delivery_seconds=round(seconds,6),
                artifact_sha256=sha256((graph.parent / "approved.dylib").read_bytes()).hexdigest(),
                mizume_sha256=sha256(binary.read_bytes()).hexdigest(), mutated_index=BROKEN_INDEX,
                rejection=item["code"], witness=witness)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-crc32c-table-proof-") as temporary:
        root = Path(temporary).resolve()
        build = root / "upstream"
        upstream.build_upstream(args.checkout.resolve(),build)
        result = trial(args.binary.resolve(), build / upstream.LIB, root / "crc32c.spg.json")
        print(json.dumps(dict(upstream=upstream.UPSTREAM, **result),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
