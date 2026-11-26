"""Choose a PNG Paeth implementation using the format's approved output condition."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import shlex
import struct
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch
import zlib

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked

VALUES = (0,1,2,3,4,5,63,64,65,127,128,129,191,192,254,255)
SAVED = [(0,0,0),(3,0,0),(30,40,20),(12,12,12)]
REFERENCE = """
#include <png.h>
#include <stdint.h>

uint32_t loaded_png_version(void) { return png_access_version_number(); }

int32_t decode_last_gray(const void *data, size_t length) {
    png_image image = {0};
    unsigned char decoded[4];
    image.version = PNG_IMAGE_VERSION;
    if (!png_image_begin_read_from_memory(&image, data, length)) {
        png_image_free(&image);
        return -1;
    }
    if (image.width != 2 || image.height != 2) {
        png_image_free(&image);
        return -1;
    }
    image.format = PNG_FORMAT_GRAY;
    int ok = png_image_finish_read(&image, 0, decoded, 0, 0);
    png_image_free(&image);
    return ok ? decoded[3] : -1;
}
"""


def chunk(kind, body):
    payload = kind + body
    return struct.pack(">I",len(body)) + payload + struct.pack(">I",zlib.crc32(payload))


def decode_predictor(decoder, left, above, upper_left):
    left,above,upper_left = (value&255 for value in (left,above,upper_left))
    first = bytes([0,upper_left,above])
    second = bytes([4,(left-upper_left)&255,0])
    image = bytes.fromhex("89504e470d0a1a0a") + chunk(b"IHDR",struct.pack(">IIBBBBB",2,2,8,0,0,0,0))
    image += chunk(b"IDAT",zlib.compress(first+second)) + chunk(b"IEND",b"")
    result = decoder(image,len(image))
    if not 0 <= result <= 255:
        raise ValueError("libpng did not decode the generated grayscale image")
    return result


def reference(work):
    pkg = run(["pkg-config","--modversion","libpng"],check=True,capture_output=True,text=True).stdout.strip()
    options = run(["pkg-config","--cflags","--libs","libpng"],check=True,capture_output=True,text=True).stdout
    source = work/"reference.c"
    image = work/library_name("reference")
    source.write_text(REFERENCE)
    run(["clang","-O2",*SHARED_COMPILER_OPTIONS,source,"-o",image,*shlex.split(options)],
        cwd=work,check=True,capture_output=True)
    library = ctypes.CDLL(str(image))
    library.loaded_png_version.restype = ctypes.c_uint32
    loaded = library.loaded_png_version()
    if pkg != f"{loaded//10000}.{loaded//100%100}.{loaded%100}":
        raise ValueError((pkg,loaded))
    decoder = library.decode_last_gray
    decoder.argtypes = [ctypes.c_char_p,ctypes.c_size_t]
    decoder.restype = ctypes.c_int32
    return decoder,pkg


def c_export(path, name="paeth"):
    result = getattr(ctypes.CDLL(str(path)), name)
    result.argtypes = [ctypes.c_int32]*3
    result.restype = ctypes.c_int32
    return result


def binding(e, block, name, expression):
    node = e.node("let",name=name,ty="i32",value=expression)
    block.append(node)
    return node


def choice(e, condition, operations):
    return e.node("if",condition=condition,then_block=e.node("block",statements=operations),
                  else_block=e.node("block",statements=[]))


def less(e, a, b):
    return e.binary("less_than",e.read(a),e.read(b))


def at_most(e, a, b):
    return e.binary("or",less(e,a,b),e.binary("equal",e.read(a),e.read(b)))


def ranges(e, block, params, normalize, absolute, optimized):
    left,above,diag = [
        binding(e,block,role,e.node("call",function=normalize,args=[e.read(param)]))
        for role,param in zip(("left_byte","above_byte","diagonal_byte"),params,strict=True)
    ]

    def subtract(a,b):
        return e.binary("subtract",e.read(a),e.read(b))

    anchor = binding(e,block,"gradient",e.binary("subtract",
        e.binary("add",e.read(left),e.read(above)),e.read(diag)))
    deltas = [subtract(above,diag),subtract(left,diag),subtract(anchor,diag)] if optimized else [
        subtract(anchor,point) for point in (left,above,diag)
    ]
    distances = [
        binding(e,block,name,e.node("call",function=absolute,args=[delta]))
        for name,delta in zip(("left_distance","above_distance","diagonal_distance"),deltas,strict=True)
    ]
    return (left,above,diag),distances


def approved_program(binary, graph):
    e = GraphEdits()
    value, = e.parameters(["value"])
    high = e.binary("logical_shift_right",e.read(value),e.integer(8))
    normalize = e.function("unsigned_byte",[value],
                           e.binary("subtract",e.read(value),e.binary("rotate_left",high,e.integer(8))))
    value, = e.parameters(["value"])
    magnitude = e.node("let",name="magnitude",ty="i32",value=e.read(value))
    negative = e.binary("less_than",e.read(value),e.integer(0))
    invert = e.node("set",binding=magnitude,value=e.binary("subtract",e.integer(0),e.read(value)))
    abs_body = e.node("block",statements=[magnitude,choice(e,negative,[invert])])
    absolute = e.node("function",name="absolute",params=[value],returns="i32",body=abs_body,result=e.read(magnitude))
    e.node("module",name="arithmetic",functions=[normalize,absolute],exports=[normalize,absolute])

    params = e.parameters(["left","above","upper_left","result"])
    block = []
    neighborhood,(da,db,dc) = ranges(e,block,params[:3],normalize,absolute,False)
    eligible = [
        e.binary("and",at_most(e,da,db),at_most(e,da,dc)),
        e.binary("and",less(e,db,da),at_most(e,db,dc)),
        e.binary("and",less(e,dc,da),less(e,dc,db)),
    ]
    conditions = [
        e.binary("and",possible,e.binary("equal",e.read(params[-1]),e.read(value)))
        for possible,value in zip(eligible,neighborhood,strict=True)
    ]
    condition = e.binary("or",conditions[0],e.binary("or",conditions[1],conditions[2]))
    predicate = e.node("function",name="nearest_with_png_priority",params=params,returns="bool",
                       body=e.node("block",statements=block),result=condition)
    e.node("module",name="spec",functions=[predicate],exports=[predicate])
    e.commit(binary,graph)
    git(graph.parent,"init","--quiet")
    approved = checkpoint(graph,"Approve the PNG selection rule before constructing the API")
    return normalize,absolute,predicate,approved


def implementation(edit, name, normalize, absolute, fault, *, strict_left=False):
    params = edit.parameters(["left","above","upper_left"])
    block = []
    (left,above,diag),(da,db,dc) = ranges(edit,block,params,normalize,absolute,True)
    result = binding(edit,block,"predictor",edit.read(diag))
    use_above = less(edit,db,dc) if fault else at_most(edit,db,dc)
    left_diag = less(edit,da,dc) if strict_left else at_most(edit,da,dc)
    use_left = edit.binary("and",at_most(edit,da,db),left_diag)
    block.append(choice(edit,use_above,[edit.node("set",binding=result,value=edit.read(above))]))
    block.append(choice(edit,use_left,[edit.node("set",binding=result,value=edit.read(left))]))
    return edit.node("function",name=name,params=params,returns="i32",
                     body=edit.node("block",statements=block),result=edit.read(result))


def set_up(binary, graph, oracle):
    normalize,absolute,predicate,approved = approved_program(binary,graph)
    previous = json.loads(graph.read_bytes())
    e = GraphEdits(revision=previous["revision"],next_id=previous["next_id"])
    correct = implementation(e,"left_above_upper_left",normalize,absolute,False)
    wrong = implementation(e,"strict_above_check",normalize,absolute,True)
    library = e.node("module",name="predictions",functions=[correct,wrong],exports=[correct,wrong])
    params = e.parameters(["left","above","upper_left"])
    hole = e.node("hole",ty="i32")
    target = e.function("paeth",params,hole)
    e.node("module",name="api",functions=[target],exports=[target])
    exported = e.node("c_export",symbol="paeth",function=target,arity=3)
    for numbers in SAVED:
        expected = decode_predictor(oracle,*numbers)
        for item in (target,exported):
            e.node("requirement",statement="Decode the independent grayscale fixture",
                   retained=True,targets=[item],inputs=list(numbers),expected_result=expected)
    e.commit(binary,graph)
    return correct,wrong,library,target,hole,params,predicate,approved


def run_case(binary, graph, oracle):
    correct,wrong,library,target,hole,params,predicate,approved = set_up(binary,graph,oracle)
    approved_nodes = json.loads(git(graph.parent,"show",f"{approved}:{graph.name}"))["nodes"]
    if str(target) in approved_nodes:
        raise ValueError("the approval must predate the implementation")
    complete = dict(op="complete_call",function=target,library=library)
    saved = graph.read_bytes()
    reply, ambiguous = call(binary,graph,"apply",dict(revision=2,edits=[complete]))
    [diagnostic] = ambiguous["diagnostics"]
    if (not reply["isError"] or diagnostic["code"] != "ambiguous_synthesis"
            or set(diagnostic["call_synthesis"]["passing"]) != {correct,wrong}
            or graph.read_bytes()!=saved):
        raise ValueError(ambiguous)

    condition = dict(kind="requirement",statement="Choose the closest neighbor with PNG priority",
                     retained=True,targets=[target],postcondition=dict(commit=approved,predicate=predicate))
    protected = checked(binary,graph,"apply",dict(revision=2,edits=[dict(op="insert",node=condition)]))
    pending = graph.read_bytes()
    request = dict(revision=protected["revision"],edits=[complete],artifact="dylib",output=library_name("selected"),receipt="summary")
    started = monotonic()
    release = checked(binary,graph,"deliver",request)
    seconds = monotonic()-started
    metrics = release["completed_call"]
    if (release["artifact"]["status"]!="published" or release["verified_postconditions_count"]!=1
            or metrics["callee"]!=correct or metrics["postcondition_trials"]!=2
            or metrics["eliminated_by_postcondition"]!=1 or metrics["native_trials"]!=1):
        raise ValueError(release)
    chosen = c_export(graph.parent/library_name("selected"))
    cases = {entry:decode_predictor(oracle,*entry) for entry in product(VALUES,repeat=3)}
    if any(chosen(*entry)!=want for entry,want in cases.items()):
        raise ValueError("the selected program disagreed with the independent libpng decoder")

    graph.write_bytes(pending)
    state = json.loads(pending)
    draft = GraphEdits(revision=state["revision"],next_id=state["next_id"])
    changed = dict(op="replace",id=hole,node=dict(kind="call",function=wrong,args=[draft.read(p) for p in params]))
    checked(binary,graph,"apply",dict(revision=state["revision"],edits=draft.requests[1:]+[changed]))
    checked(binary,graph,"build",dict(artifact="dylib",output=library_name("wrong-control")))
    faulty = c_export(graph.parent/library_name("wrong-control"))
    differences = sum(faulty(*entry)!=want for entry,want in cases.items())
    if (differences == 0 or cases[(0,3,1)] != 3 or faulty(0,3,1) != 1
            or any(faulty(*entry)!=decode_predictor(oracle,*entry) for entry in SAVED)):
        raise ValueError(("incorrect fault control",differences))
    return dict(cases=len(cases),bad_candidate_differences=differences,ambiguous_with_saved_examples=2,
                selected_candidates=1,postcondition_trials=metrics["postcondition_trials"],
                native_trials=metrics["native_trials"],publication_seconds=round(seconds,6),
                approved_graph_nodes=len(approved_nodes),old_source_contains_target=False,tool_argument_bytes=len(json.dumps(request,separators=(",",":")).encode()),
                known_tie={"input":[0,3,1],"oracle":3,"faulty":1})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--z3",type=Path,required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-png-paeth-") as temporary:
        root = Path(temporary).resolve()
        oracle,version = reference(root)
        with patch.dict(os.environ,{"MIZUME_Z3":str(args.z3.resolve())}):
            data = run_case(binary,root/"paeth.spg.json",oracle)
        data.update(libpng=version,mizume_sha256=sha256(binary.read_bytes()).hexdigest())
        print(json.dumps(data,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
