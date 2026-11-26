"""Prove the complete QOI small-difference record and check an independent C decoder."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT

CHANNELS = ("red","green","blue","alpha")
REFERENCE = """
#define QOI_IMPLEMENTATION
#include "qoi.h"

unsigned decode_diff(int r, int g, int b, int a, int instruction) {
    unsigned char data[] = {
        'q','o','i','f', 0,0,0,2, 0,0,0,1, 4,0,
        255,(unsigned char)r,(unsigned char)g,(unsigned char)b,(unsigned char)a,
        0x40 | (instruction & 63), 0,0,0,0,0,0,0,1
    };
    qoi_desc desc;
    unsigned char *pixels = qoi_decode(data,sizeof(data),&desc,4);
    if (!pixels || desc.width != 2 || desc.height != 1 || desc.channels != 4) abort();
    unsigned word = pixels[4] | (unsigned)pixels[5]<<8 | (unsigned)pixels[6]<<16 | (unsigned)pixels[7]<<24;
    QOI_FREE(pixels);
    return word;
}
"""


def load_boundary(path, name):
    library = ctypes.CDLL(str(path))
    function = getattr(library,name)
    function.argtypes = [ctypes.c_int32]*5
    function.restype = ctypes.c_uint32
    return function


def decoder(qoi, work):
    header = git(qoi,"show",f"{QOI_COMMIT}:qoi.h")
    (work/"qoi.h").write_bytes(header)
    source = work/"oracle.c"
    source.write_text(REFERENCE)
    library = work/"oracle.dylib"
    run(["clang","-std=c11","-O2","-dynamiclib",source,"-o",library],check=True,capture_output=True)
    return load_boundary(library,"decode_diff"),sha256(header).hexdigest()


def build_graph(binary, graph, upstream):
    e = GraphEdits()
    fields = {channel:e.node("record_field",name=channel,ty="i32") for channel in CHANNELS}
    record = e.node("record_type",name="Pixel",fields=list(fields.values()))
    input_pixel = e.node("parameter",name="pixel",ty=dict(record=record))
    opcode, = e.parameters(["instruction"])
    statements = []

    def low(value, width):
        binding = e.node("let",name=f"masked_{len(statements)}",ty="i32",value=value)
        statements.append(binding)
        high = e.binary("logical_shift_right",e.read(binding),e.integer(width))
        return e.binary("subtract",e.read(binding),e.binary("rotate_left",high,e.integer(width)))

    transformed = {}
    for channel in CHANNELS:
        value = e.node("record_get",value=e.read(input_pixel),field=fields[channel])
        if channel != "alpha":
            shift = {"red":4,"green":2,"blue":0}[channel]
            shifted = e.binary("logical_shift_right",e.read(opcode),e.integer(shift))
            delta = e.binary("subtract",low(shifted,2),e.integer(2))
            value = e.binary("add",value,delta)
        transformed[fields[channel]] = low(value,8)
    output = e.node("record_value",record=record,fields=[dict(field=field,value=value)
                                                        for field,value in transformed.items()])
    function = e.node("function",name="apply_diff",params=[input_pixel,opcode],returns=dict(record=record),
                      body=e.node("block",statements=statements),result=output)

    arguments = e.parameters([*CHANNELS,"instruction"])
    pixel = e.node("record_value",record=record,fields=[dict(field=fields[channel],value=e.read(binding))
                                                       for channel,binding in zip(CHANNELS,arguments)])
    transformed_arg = e.node("call",function=function,args=[pixel,e.read(arguments[-1])])
    result = e.node("let",name="result",ty=dict(record=record),value=transformed_arg)
    pieces = [e.node("record_get",value=e.read(result),field=field) for field in fields.values()]
    packed = pieces[0]
    for shift,part in enumerate(pieces[1:],start=1):
        packed = e.binary("add",packed,e.binary("rotate_left",part,e.integer(shift*8)))
    native = e.node("function",name="apply_diff_word",params=arguments,returns="i32",
                    body=e.node("block",statements=[result]),result=packed)
    e.node("module",name="qoi",functions=[function,native],exports=[function,native])
    boundary = e.node("c_export",function=native,symbol="apply_diff_word",arity=5)
    for channel_value in (0,1,127,255):
        fixed = [channel_value]*4+[0x6a]
        expected = upstream(*fixed)
        e.node("requirement",statement="Keep a grayscale small-difference pixel",targets=[boundary],
               retained=True,inputs=fixed,expected_result=ctypes.c_int32(expected).value)
        shape = dict(record=record,fields={field:channel_value for field in fields.values()})
        e.node("requirement",statement="Keep every component in the grayscale record",targets=[function],
               retained=True,inputs=[shape,0x6a],expected_result=shape)
    e.commit(binary,graph)
    git(graph.parent,"init","--quiet")
    baseline = checkpoint(graph,"Approve the small-difference record behavior")
    return record,fields,function,output,transformed,baseline


def packed(value, fields):
    return sum((value["fields"][str(fields[channel])] & 255) << (8*index) for index,channel in enumerate(CHANNELS))


def run_case(binary, graph, upstream):
    record,fields,function,output,transformed,baseline = build_graph(binary,graph,upstream)
    retained = dict(op="insert",node=dict(kind="requirement",statement="Preserve all output components",
                    targets=[function],retained=True,preserve_result_from=baseline))
    protection = checked(binary,graph,"apply",dict(revision=1,verify=True,edits=[retained]))
    [proof] = protection["verified_result_equivalence"]
    release = checkpoint(graph,"Approve the recorded result condition")
    reorder = dict(op="replace",id=record,node=dict(kind="record_type",name="Pixel",
                       fields=[fields[channel] for channel in ("alpha","blue","red","green")]))
    request = dict(revision=2,edits=[reorder],artifact="dylib",output="logical-record.dylib",preserve_from=release)
    started = monotonic()
    delivered = checked(binary,graph,"deliver",request)
    publication_seconds = monotonic()-started
    if delivered["artifact"]["status"] != "published" or delivered["verified_result_equivalence"] != [proof]:
        raise ValueError(delivered)
    working = load_boundary(graph.parent/"logical-record.dylib","apply_diff_word")
    cases = [(*previous,0x40+instruction) for previous in product((0,1,127,255),repeat=4)
             for instruction in range(64)]
    if any(working(*case) != upstream(*case) for case in cases):
        raise ValueError("the record migration changed an independent decoded pixel")

    swapped = dict(transformed)
    red,alpha = fields["red"],fields["alpha"]
    swapped[red],swapped[alpha] = swapped[alpha],swapped[red]
    fault = dict(op="replace",id=output,node=dict(kind="record_value",record=record,
                 fields=[dict(field=field,value=value) for field,value in swapped.items()]))
    original = graph.read_bytes()
    started = monotonic()
    reply, refused = call(binary,graph,"deliver",dict(request,revision=3,edits=[fault],output="fault.dylib"))
    refusal_seconds = monotonic()-started
    [issue] = refused["diagnostics"]
    if (not reply["isError"] or issue["code"] != "result_equivalence_failed"
            or graph.read_bytes() != original or (graph.parent/"fault.dylib").exists()):
        raise ValueError(refused)
    witness = issue["result_equivalence"]
    previous,opcode = witness["inputs"]
    rgba = [previous["fields"][str(fields[ch])] for ch in CHANNELS]
    before = packed(witness["baseline_result"],fields)
    after = packed(witness["candidate_result"],fields)
    if before == after or before != upstream(*rgba,opcode):
        raise ValueError(witness)

    checked(binary,graph,"apply",dict(revision=3,edits=[fault]))
    report = checked(binary,graph,"verify",dict(summary=True))
    if report["failed"] or report["native_checks"] != 8 or report["result_equivalence_summary"]["different"] != 1:
        raise ValueError(report)
    checked(binary,graph,"build",dict(artifact="dylib",output="fault-control.dylib"))
    wrong = load_boundary(graph.parent/"fault-control.dylib","apply_diff_word")
    if after != wrong(*rgba,opcode):
        raise ValueError("the independently exercised C boundary disagreed with the proof witness")
    disagreements = sum(wrong(*case) != upstream(*case) for case in cases)
    if not disagreements:
        raise ValueError("independent test inputs did not expose the injected fault")
    return dict(native_observations=len(cases),fault_disagreements=disagreements,
                saved_examples_accepted_in_fault=report["native_checks"],publication_seconds=round(publication_seconds,6),
                refusal_seconds=round(refusal_seconds,6),witness_rgba=[value&255 for value in rgba],
                witness_operation=0x40|(opcode&63),reference_word=before,fault_word=after)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--z3",type=Path,required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-qoi-public-record-") as work:
        root = Path(work).resolve()
        oracle,header = decoder(args.qoi.resolve(),root)
        with patch.dict(os.environ,{"MIZUME_Z3":str(args.z3.resolve())}):
            result = run_case(binary,root/"qoi.spg.json",oracle)
        print(json.dumps(dict(qoi=QOI_COMMIT,header_sha256=header,mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                              **result),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
