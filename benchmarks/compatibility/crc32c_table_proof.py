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
from benchmarks.native.native_format import library_name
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


def lookup_step(edits, name="lookup_step", corrupt_at=None):
    params, state = initialize(edits)
    terms = [signed(bitwise_remainder(index)) for index in range(256)]
    if corrupt_at is not None:
        terms[corrupt_at] ^= 1
    lookup = dict(kind="i32_table", index=low_byte(edits, edits.read(state)), values=terms, default=0)
    table = edits.node(**lookup)
    high = edits.binary("logical_shift_right", edits.read(state), edits.integer(8))
    combined = edits.binary("bit_xor", high, table)
    result = edits.binary("bit_xor", combined, edits.integer(-1))
    function = edits.node("function", name=name, params=list(params), returns="i32",
                          body=edits.node("block", statements=[state]), result=result)
    return function, table, lookup


def c_entry(edits, function, symbol, params):
    return edits.node("c_export", symbol=symbol, function=function,
                      signature=dict(params=params, returns="u32"))


def setup(binary, graph, whole_buffer, select_update):
    edits = GraphEdits()
    baseline = bitwise_step(edits)
    candidate, table, definition = lookup_step(edits)
    if whole_buffer:
        public, call_id, invocation, increment = edits.byte_fold("crc32c_extend", baseline)
        export = c_entry(edits, public, "crc32c_extend", ["u32","const_u8_bytes"])
        data = edits.node("parameter", name="data", ty="byte_view")
        value = edits.function("crc32c_value", [data],
                               edits.node("call", function=public, args=[edits.integer(0),edits.read(data)]))
        c_entry(edits, value, "crc32c_value", ["const_u8_bytes"])
        api = [public,value]
    else:
        params = edits.parameters(("seed", "octet"))
        invocation = dict(kind="call", function=baseline, args=[edits.read(arg) for arg in params])
        call_id = edits.node(**invocation)
        public = edits.function("extend_byte", params, call_id)
        export = c_entry(edits, public, "extend_byte", ["u32","u32"])
        increment = None
        api = [public]
    alternatives = []
    library = None
    crc32c_functions = [baseline,candidate,*api]
    if select_update:
        alternatives = [lookup_step(edits, f"altered_{index}", corrupt_at=index)[0] for index in (113, 211)]
        choices = [candidate,*alternatives]
        library = edits.node("module", name="updates", functions=choices, exports=choices)
        crc32c_functions = [baseline,*api]
    edits.node("module", name="crc32c", functions=crc32c_functions, exports=api)
    for seed, octet in ((0,0), (1,0xab), (0xffffffff,0xff), (0x80000000,0x51)):
        fixture = [octet] if whole_buffer else octet
        edits.node("requirement", statement="The C entry preserves the Castagnoli checksum", retained=True,
                   targets=[export], inputs=[signed(seed),fixture],
                   expected_result=signed(upstream.checksum(seed, bytes([octet]))))
    edits.commit(binary, graph)
    git(graph.parent,"init","--quiet")
    git(graph.parent,"add",graph.name)
    git(graph.parent,"commit","--quiet","-m","Approve the bitwise CRC32C step")
    approved = git(graph.parent,"rev-parse","HEAD").stdout.strip()
    return approved, public, call_id, dict(invocation,function=candidate), table, definition, increment, library, alternatives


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


def buffer_observations(checkout, candidate, original, witness):
    consumer = upstream.compile_client(checkout, original, original.parent / "consumer")
    cases = list(upstream.corpus())
    approved = upstream.observe(consumer, original, cases)
    observed = upstream.observe(consumer, candidate, cases)
    if (any(approved["mismatches"].values()) or any(observed["mismatches"].values())
            or approved["output_sha256"] != observed["output_sha256"]):
        raise ValueError(("C consumer rejected the table implementation", observed))
    seed, octets = witness["inputs"]
    payload = bytes(octets)
    reference = crc32c_call(original)
    accepted = crc32c_call(candidate)
    expected = reference(seed & WORD_MASK, payload, len(payload))
    if ((witness["baseline_result"] & WORD_MASK) != expected
            or accepted(seed & WORD_MASK, payload, len(payload)) != expected
            or (witness["candidate_result"] & WORD_MASK) == expected
            or len(payload) != 1):
        raise ValueError(("the original library did not corroborate the whole-buffer witness", witness))
    return observed


def subtree(binary, graph, root):
    found = ok(binary,graph,"nodes",{"subtree":root})["subtree"]
    if found["next_after"] is not None:
        raise ValueError("the fixture has more nodes than one subtree page")
    return found["nodes"]


def blank_traversal(binary, graph, target):
    row, = ok(binary,graph,"nodes",{"ids":[target]})["nodes"]
    function = row["node"]
    body, hole = function["body"], function["result"]
    edits = [
        dict(op="replace",id=body,node=dict(kind="block",statements=[])),
        dict(op="replace",id=hole,node=dict(kind="hole",ty=function["returns"])),
    ]
    edits += [dict(op="remove",id=row["id"])
              for row in subtree(binary,graph,body) if row["id"] != body]
    return hole, edits


def trial(binary, checkout, original, graph, whole_buffer, select_update=False, construct_fold=False):
    (approved, public, call_id, invocation, table, definition,
     increment, library, alternatives) = setup(binary, graph, whole_buffer, select_update)
    artifact = upstream.LIB if whole_buffer else library_name("approved")
    condition = dict(op="insert", node=dict(kind="requirement", statement="Preserve every CRC32C extension",
        retained=True, targets=[public], preserve_result_from=approved))
    if select_update:
        preparation = [condition]
        if construct_fold:
            hole, discard = blank_traversal(binary,graph,public)
            preparation.extend(discard)
        revision = ok(binary, graph, "apply", dict(revision=1, edits=preparation))["revision"]
        edits = [dict(op="complete_call", function=public, library=library)]
        if construct_fold:
            edits[0]["byte_fold"] = True
    else:
        revision = 1
        edits = [dict(op="replace",id=call_id,node=invocation), condition]
    started = monotonic()
    accepted = ok(binary, graph, "deliver", dict(revision=revision, edits=edits, artifact="dylib",
                  output=artifact, preserve_from=approved, receipt="summary"))
    seconds = monotonic() - started
    if accepted["verified_result_equivalence_count"] != 1 or accepted["artifact"]["status"] != "published":
        raise ValueError(("table replacement was not proved and published", accepted))
    before = graph.read_bytes()
    revision = accepted["revision"]
    if select_update:
        completion = accepted["completed_call"]
        expected = dict(function=public, call=call_id, callee=invocation["function"], native_trials=1,
                        equivalence_trials=3, eliminated_by_equivalence=2)
        if construct_fold:
            new_call = completion["call"]
            if new_call == call_id or accepted["change_counts"] != dict(
                added=20,updated=2,removed=0,entry_changed=False
            ):
                raise ValueError(("unexpected nodes in the constructed traversal", accepted))
            call_id = new_call
            expected.update(hole=hole,call=new_call)
            increment, = [row["id"] for row in subtree(binary,graph,public)
                          if row["node"]["kind"] == "size" and int(row["node"]["value"]) == 1]
        if completion != expected:
            raise ValueError(("the Kernel should find the sole whole-buffer-compatible update", completion))
        if construct_fold:
            row, = ok(binary,graph,"nodes",{"ids":[call_id]})["nodes"]
            invocation = row["node"]
    broken = dict(definition, values=definition["values"].copy())
    broken["values"][BROKEN_INDEX] ^= 1
    change = dict(op="replace",id=table,node=broken)
    faulty_output = library_name("fault")
    reply, refusal = call(binary, graph, "deliver", dict(revision=revision, edits=[change], artifact="dylib",
                          output=faulty_output, diagnostics="summary"))
    item, = refusal["diagnostics"]
    witness = item["result_equivalence"]
    if (not reply["isError"] or item["code"] != "result_equivalence_failed"
            or witness["status"] != "different" or graph.read_bytes() != before
            or (graph.parent / faulty_output).exists()):
        raise ValueError(("a one-entry regression must be rejected by the retained proof", refusal))
    seed, octet = witness["inputs"]
    if whole_buffer:
        octet, = octet
    if (((seed ^ -1) ^ octet) & 255) != BROKEN_INDEX:
        raise ValueError(("counterexample did not touch the modified entry", witness))
    shadow = graph.parent / "independent-fault"
    shadow.mkdir()
    candidate = shadow / graph.name
    candidate.write_bytes(before)
    ok(binary, candidate, "apply", dict(revision=revision, edits=[change]))
    saved_examples = ok(binary, candidate, "verify", {})["function_checks"]
    if len(saved_examples) != 4 or not all(case["passed"] for case in saved_examples):
        raise ValueError("the retained examples should miss this deliberately uncovered cell")

    library = graph.parent / artifact
    result = dict(approved_table_entries=256, whole_buffer=whole_buffer,
                  passing_examples_on_fault=len(saved_examples), proof_and_delivery_seconds=round(seconds,6),
                  artifact_sha256=sha256(library.read_bytes()).hexdigest(),
                  mizume_sha256=sha256(binary.read_bytes()).hexdigest(), mutated_index=BROKEN_INDEX,
                  rejection=item["code"], witness=witness)
    if whole_buffer:
        observed = buffer_observations(checkout, library, original, witness)
        result["independent_observations"] = observed["records"] * len(upstream.FIELDS)
        result["consumer"] = observed
        skip = dict(op="replace", id=increment, node=dict(kind="size", value=2))
        skipped_output = library_name("skipping")
        reply, refusal = call(binary, graph, "deliver", dict(revision=revision, edits=[skip], artifact="dylib",
                              output=skipped_output, diagnostics="summary"))
        issue, = refusal["diagnostics"]
        if (not reply["isError"] or issue["code"] != "result_equivalence_unresolved"
                or issue["result_equivalence"]["reason"] != "byte_traversal_not_supported"
                or issue["result_equivalence"]["side"] != "candidate" or graph.read_bytes() != before
                or (graph.parent / skipped_output).exists()):
            raise ValueError(("the proof must refuse changes to the traversal", refusal))
        result["changed_traversal"] = issue["result_equivalence"]
    else:
        result["independent_observations"] = independent_observations(library, original, witness)
    if select_update:
        passed = {}
        for alternative in alternatives:
            candidate.write_bytes(before)
            edit = dict(op="replace",id=call_id,node=dict(invocation,function=alternative))
            ok(binary, candidate, "apply", dict(revision=revision, edits=[edit]))
            checks = ok(binary, candidate, "verify", {})["function_checks"]
            if len(checks) != len(saved_examples) or not all(row["passed"] for row in checks):
                raise ValueError(("the alternative must pass the sparse native examples", alternative, checks))
            passed[alternative] = len(checks)
        result["selection"] = dict(completion=completion, wrong_candidates_native_passed=passed,
                                   edit_bytes=len(json.dumps(edits[0],separators=(",",":")).encode()),
                                   change_counts=accepted["change_counts"])
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--whole-buffer", action="store_true",
                        help="also prove the read-only sequential loop around the byte update")
    parser.add_argument("--select-update", action="store_true",
                        help="select the unique valid update from three implementations")
    parser.add_argument("--construct-fold", action="store_true",
                        help="construct the whole traversal from the approved update choices")
    args = parser.parse_args()
    select_update = args.select_update or args.construct_fold
    checkout = args.checkout.resolve()
    with TemporaryDirectory(prefix="mizume-crc32c-table-proof-") as temporary:
        root = Path(temporary).resolve()
        build = root / "upstream"
        upstream.build_upstream(checkout,build)
        result = trial(args.binary.resolve(), checkout, build / upstream.LIB,
                       root / "crc32c.spg.json", args.whole_buffer or select_update,
                       select_update, args.construct_fold)
        print(json.dumps(dict(upstream=upstream.UPSTREAM, **result),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
