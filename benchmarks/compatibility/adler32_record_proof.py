"""Validate an Adler-32 byte traversal whose state is a two-field SPG record."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import zlib

from benchmarks.compatibility.crc32c_table_proof import ok, signed
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.upstream_abi import output
from benchmarks.recovery.literal_repair_replay import call


MODULUS = 65521
U32_MASK = (1 << 32) - 1


def low_half(edits, word):
    shifted = edits.binary("multiply",word,edits.integer(1 << 16))
    return high_half(edits,shifted)


def high_half(edits, word):
    return edits.binary("logical_shift_right",word,edits.integer(16))


def reduce_modulo(edits, *, rewritten):
    value, = edits.parameters(["value"])
    statements = []
    current = value
    # 2**16 is congruent to 15 modulo 65521. After two folds, the
    # unsigned 32-bit input lies between 0 and 65760.
    for level in range(2):
        upper = edits.node("let", name=f"upper_{level}", ty="i32",
                           value=high_half(edits,edits.read(current)))
        if rewritten:
            scaled = edits.binary("subtract",
                       edits.binary("multiply",edits.read(upper),edits.integer(16)), edits.read(upper))
        else:
            scaled = edits.binary("multiply",edits.read(upper),edits.integer(15))
        value_sum = edits.binary("add",low_half(edits,edits.read(current)),scaled)
        current = edits.node("let", name=f"folded_{level}", ty="i32", value=value_sum)
        statements.extend([upper,current])
    less = edits.binary("less_than",edits.read(current),edits.integer(MODULUS))
    reduced = edits.binary("subtract",edits.read(current),edits.integer(MODULUS))
    assign = edits.node("set",binding=current,value=reduced)
    statements.append(edits.node("if", condition=less,
                                 then_block=edits.node("block",statements=[]),
                                 else_block=edits.node("block",statements=[assign])))
    return edits.node("function", name="shift_reduce" if rewritten else "multiply_reduce",
                      params=[value], returns="i32", result=edits.read(current),
                      body=edits.node("block",statements=statements))


def field(edits, record, key):
    return edits.node("record_get", value=edits.read(record), field=key)


def step(edits, name, state, fields, reduce):
    low, high = fields
    previous = edits.node("parameter",name="previous",ty=state)
    octet, = edits.parameters(["octet"])
    a = edits.binary("add",field(edits,previous,low),edits.read(octet))
    update_a = edits.node("let",name="a",ty="i32",value=edits.node("call",function=reduce,args=[a]))
    b = edits.binary("add",field(edits,previous,high),edits.read(update_a))
    update_b = edits.node("call",function=reduce,args=[b])
    complete = dict(kind="record_value",record=state["record"],
                    fields=[dict(field=low,value=edits.read(update_a)),dict(field=high,value=update_b)])
    result = edits.node(**complete)
    function = edits.node("function",name=name,params=[previous,octet],returns=state,result=result,
                          body=edits.node("block",statements=[update_a]))
    swapped = dict(complete,fields=[dict(field=low,value=update_b),
                                   dict(field=high,value=complete["fields"][0]["value"])])
    return function, dict(op="replace",id=result,node=swapped)


def c_entry(edits, target, state, fields):
    low, high = fields
    seed, = edits.parameters(["seed"])
    data = edits.node("parameter",name="data",ty="byte_view")
    start = edits.node("record_value",record=state["record"],fields=[
        dict(field=low,value=low_half(edits,edits.read(seed))),
        dict(field=high,value=high_half(edits,edits.read(seed))),
    ])
    called = edits.node("call",function=target,args=[start,edits.read(data)])
    accumulated = edits.node("let",name="accumulated",ty=state,value=called)
    high_word = edits.binary("multiply",field(edits,accumulated,high),edits.integer(1 << 16))
    packed = edits.binary("add",high_word,field(edits,accumulated,low))
    entry = edits.node("function",name="adler32_seeded",params=[seed,data],returns="i32",result=packed,
                       body=edits.node("block",statements=[accumulated]))
    boundary = edits.node("c_export",symbol="adler32_seeded",function=entry,
                          signature=dict(params=["u32","const_u8_bytes"],returns="u32"))
    return entry, boundary


def prepare(binary, graph):
    e = GraphEdits()
    fields = [e.node("record_field",name=name,ty="i32") for name in ("low","high")]
    record = dict(kind="record_type",name="AdlerState",fields=fields)
    state = dict(record=e.node(**record))
    legacy_reduction = reduce_modulo(e,rewritten=False)
    revised_reduction = reduce_modulo(e,rewritten=True)
    legacy, _ = step(e,"legacy",state,fields,legacy_reduction)
    revised, swapped = step(e,"revised",state,fields,revised_reduction)
    fold, position, argument_map, _ = e.byte_fold("fold",legacy,state)
    entry, boundary = c_entry(e,fold,state,fields)
    e.node("module",name="adler32",functions=[legacy_reduction,revised_reduction,legacy,revised,fold,entry],
           exports=[fold,entry])
    for octet in (0,37,255):
        e.node("requirement",statement="Keep the public Adler-32 result",retained=True,targets=[boundary],
               inputs=[1,[octet]],expected_result=signed(zlib.adler32(bytes([octet]),1)))
    e.commit(binary,graph)
    git(graph.parent,"init","--quiet")
    git(graph.parent,"add",graph.name)
    git(graph.parent,"commit","--quiet","-m","Approve the Adler-32 byte traversal")
    approved = git(graph.parent,"rev-parse","HEAD").stdout.strip()
    edits = [
        dict(op="replace",id=state["record"],node=dict(record,fields=list(reversed(fields)))),
        dict(op="replace",id=position,node=dict(argument_map,function=revised)),
        dict(op="insert",node=dict(kind="requirement",statement="Preserve the full Adler-32 state",
                                  retained=True,targets=[fold],preserve_result_from=approved)),
    ]
    return edits, swapped, fields


def corroborate(witness, fields):
    low_key, high_key = map(str,fields)
    state, byte = witness["inputs"]
    octet, = byte
    low = ((state["fields"][low_key] + octet) & U32_MASK) % MODULUS
    high = ((state["fields"][high_key] + low) & U32_MASK) % MODULUS
    expected = {low_key:low,high_key:high}
    if (low == high or witness["baseline_result"]["fields"] != expected
            or witness["candidate_result"]["fields"] != {low_key:high,high_key:low}):
        raise ValueError(("independent integer computation did not confirm the field swap", witness, expected))


def observe(library):
    entry = ctypes.CDLL(str(library)).adler32_seeded
    entry.argtypes = (ctypes.c_uint32,ctypes.c_void_p,ctypes.c_size_t)
    entry.restype = ctypes.c_uint32
    seen = 0
    for size in (0,1,2,33,4096,5551,5552,5553,65536):
        payloads = dict.fromkeys((bytes(size),b"\xff"*size,bytes((i*131+19)&255 for i in range(size))))
        for data in payloads:
            for seed in (0,1,0x12345678,0xfff0fff0):
                expected = zlib.adler32(data,seed)
                if entry(seed,data,len(data)) != expected:
                    raise ValueError(("C entry disagrees with zlib for a canonical seed", size, seed, expected))
                seen += 1
    return seen


def restore(binary, graph, swapped, keep_field, requirement):
    tracked = json.loads(output(binary,"track-ids",graph))
    approved = json.loads(graph.read_bytes())
    git(graph.parent,"add",graph.name)
    git(graph.parent,"commit","--quiet","-m","Approve the reordered state and rewritten reduction")
    reference = git(graph.parent,"rev-parse","HEAD").stdout.strip()
    field_id = str(keep_field)
    new_field = dict(approved["nodes"][field_id], name="prefix_low")
    rename = dict(op="replace",id=keep_field,node=new_field)
    revision = ok(binary,graph,"apply",dict(revision=tracked["revision"],edits=[swapped,rename]))["revision"]
    operation = dict(op="restore_result_fields",requirement=requirement,reference_commit=reference)
    receipt = ok(binary,graph,"deliver",dict(revision=revision,edits=[operation],artifact="dylib",
                                          output="recovered.dylib"))
    if receipt.get("result_field_repair",{}).get("repaired_records") != 1:
        raise ValueError(("only the incorrect result record should have been repaired", receipt))
    repaired = json.loads(graph.read_bytes())["nodes"]
    result_id = str(swapped["id"])
    expected = dict(approved["nodes"], **{field_id:new_field})
    actual_fields = {row["field"]:row["value"] for row in repaired[result_id]["fields"]}
    expected_fields = {row["field"]:row["value"] for row in expected[result_id]["fields"]}
    if actual_fields != expected_fields or {k:v for k,v in repaired.items() if k != result_id} != {
        k:v for k,v in expected.items() if k != result_id
    }:
        raise ValueError("recovery discarded a legitimate change")
    return dict(restored=receipt["result_field_repair"], preserved_field_name=new_field["name"],
                independent_native_observations=observe(graph.parent/"recovered.dylib"))


def exercise(binary, root, repair):
    graph = root / "adler32.spg.json"
    edits, swapped, fields = prepare(binary,graph)
    accepted = ok(binary,graph,"deliver",dict(revision=1,edits=edits,artifact="dylib",output="adler32.dylib"))
    if accepted["artifact"]["status"] != "published" or len(accepted["verified_result_equivalence"]) != 1:
        raise ValueError(("the record state change must preserve every input", accepted))
    before = graph.read_bytes()
    envelope, refusal = call(binary,graph,"deliver",dict(revision=2,edits=[swapped],
                                                        artifact="dylib",output="swapped.dylib"))
    diagnostic, = refusal["diagnostics"]
    if (not envelope["isError"] or diagnostic["code"] != "result_equivalence_failed"
            or graph.read_bytes() != before or (root / "swapped.dylib").exists()):
        raise ValueError(("an incorrect state field mapping must stop publication",refusal))
    witness = diagnostic["result_equivalence"]
    corroborate(witness,fields)

    shadow = root / "shadow"
    shadow.mkdir()
    candidate = shadow / graph.name
    candidate.write_bytes(before)
    ok(binary,candidate,"apply",dict(revision=2,edits=[swapped]))
    tests = ok(binary,candidate,"verify",{})["function_checks"]
    if len(tests) != 3 or not all(row["passed"] for row in tests):
        raise ValueError("the saved single-byte examples must miss the field swap")

    library = root / "adler32.dylib"
    result = dict(zlib=zlib.ZLIB_RUNTIME_VERSION, independent_native_observations=observe(library),
                  passing_examples_on_fault=len(tests), witness=witness,
                  mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                  artifact_sha256=sha256(library.read_bytes()).hexdigest())
    if repair:
        result["recovery"] = restore(binary, graph, swapped, fields[0],
                                     accepted["verified_result_equivalence"][0])
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--recover",action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-adler32-proof-") as directory:
        print(json.dumps(exercise(args.binary.resolve(),Path(directory).resolve(),args.recover),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
