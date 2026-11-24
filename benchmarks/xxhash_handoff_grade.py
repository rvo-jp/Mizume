"""Verify native XXH32 outputs, saved examples, and use of the retained four-byte reads."""
import argparse
import ctypes
import json
from pathlib import Path
import sys
import tempfile

from api_migration import submit
from compare import run
from literal_repair_replay import call
from public_migration import wrap
from upstream_abi import output
from xxhash_contracts import reference_data
from xxhash_history import check_consumers, edit_graph
from xxhash_history_controls import CRATE, build, run_examples, saved_examples
from xxhash_migration import LIB, LENGTHS, OFFSETS, SEEDS, UPSTREAM, link_original_client


def changed_words(upstream, data):
    # Independent oracle: toggle the low bit of each complete little-endian input word,
    # then call the unmodified upstream library. Keep trailing bytes untouched.
    library = ctypes.CDLL(str(upstream))
    reference = library.XXH32
    reference.argtypes = [ctypes.c_void_p,ctypes.c_size_t,ctypes.c_uint32]
    reference.restype = ctypes.c_uint32
    toggle = bytes(i ^ 1 for i in range(256))
    oracle = {}
    for n in LENGTHS:
        end = n - n % 4
        for offset in OFFSETS:
            buffer = bytearray(data[offset:offset+n])
            buffer[:end:4] = buffer[:end:4].translate(toggle)
            raw = bytes(buffer)
            for seed in SEEDS:
                oracle[n,offset,seed] = wrap(reference(raw,n,seed))
    return oracle


def change_word_read(arm, project, binary):
    if arm == "coctra":
        graph = project/"solution.spg.json"
        state = json.loads(graph.read_bytes())
        helpers = [n for n in state["nodes"].values() if n.get("name")=="little_endian_word" and n["kind"]=="function"]
        if len(helpers)!=1 or state["nodes"][str(helpers[0]["result"])]["kind"] != "view_u32_le":
            raise ValueError("word_read_unavailable")
        node = helpers[0]["result"]
        next_id = state["next_id"]
        edit_graph(binary,graph,[{"op":"insert","node":state["nodes"][str(node)]},
                                  {"op":"insert","node":{"kind":"i32","value":1}},
                                  {"op":"replace","id":node,"node":{"kind":"binary","op":"bit_xor",
                                                                    "left":next_id,"right":next_id+1}}],verify=False)
    elif arm == "cpp":
        header = project/"xxhash.h"
        text = header.read_text()
        operation = "xxh_u32 val;\n    memcpy(&val, memPtr, sizeof(val));\n    return val;"
        if text.count(operation)!=1:
            raise ValueError("word_read_unavailable")
        header.write_text(text.replace(operation,operation.replace("return val;","return val ^ 1U;")))
    else:
        # The registered xxh32 feature instantiates the unaligned primitive for u32.
        # Perturb its typed result; the private probe adds no pointer manipulation.
        source = project/CRATE/"src/utils.rs"
        text = source.read_text()
        signature = "fn get_unaligned_chunk<T: Copy>"
        read = "ptr::read_unaligned(input.as_ptr().add(offset) as *const T)"
        if text.count(signature)!=1 or text.count(read)!=1:
            raise ValueError("word_read_unavailable")
        trait = "\npub trait ProbeWord { fn probe(self) -> Self; }\nimpl ProbeWord for u32 { fn probe(self) -> Self { self ^ 1 } }\n"
        source.write_text(text.replace(signature,"fn get_unaligned_chunk<T: Copy + ProbeWord>")
                          .replace(read,read+".probe()") + trait)


def upstream_client(checkout, root):
    if output("git","rev-parse","HEAD",cwd=checkout) != UPSTREAM or output("git","status","--porcelain",cwd=checkout):
        raise ValueError("expected pinned clean xxHash checkout")
    lib = root/LIB
    output("clang","-std=c17","-O2","-dynamiclib",checkout/"xxhash.c","-Wl,-install_name,@rpath/"+LIB,"-o",lib)
    return link_original_client(root,checkout,lib)


def protect_graph(binary, graph, approved):
    state = json.loads(graph.read_bytes())
    protected = {i:n for i,n in approved["nodes"].items() if n["kind"] in ("requirement","c_export")}
    if any(state["nodes"].get(i)!=n for i,n in protected.items()):
        raise ValueError("changed_requirement_or_c_export")
    result, report = call(binary,graph,"verify",{})
    ids = {int(i) for i,n in protected.items() if n["kind"]=="requirement"}
    passed = {c["requirement"] for c in report.get("function_checks",[]) if c["passed"]}
    if (result["isError"] or not ids.issubset(passed) or
            any(not c["passed"] for group in ("function_checks","checks") for c in report.get(group,[]))):
        raise ValueError("saved_example_failed")
    return sorted(passed)


def grade_copy(arm, project, binary, upstream, approved=None):
    """project is a clean, disposable copy. The substitution changes that copy."""
    normal, _ = reference_data()
    checks = {}
    if arm=="coctra":
        checks["verified_requirements"] = protect_graph(binary,project/"solution.spg.json",approved)
    with tempfile.TemporaryDirectory() as temp:
        for mode in ("ordinary","word_probe"):
            directory = Path(temp).resolve()/mode
            directory.mkdir()
            if mode=="word_probe":
                change_word_read(arm,project,binary)
            if arm=="coctra":
                submit(binary,project/"solution.spg.json",[{"op":"compile","artifact":"dylib","output":str(directory/LIB)}])
            else:
                build(arm,project,directory)
                if mode=="ordinary":
                    checks["saved_examples"] = run_examples(project,directory/LIB,saved_examples(normal,True),False)
            # Keep user-generated native code in a separate process with a deadline.
            code,out,_,_ = run([sys.executable,__file__,"probe",directory,upstream,mode],directory,30)
            if code != 0:
                raise ValueError(mode+"_consumer_failed")
            checks[mode] = json.loads(out)
    return checks


def probe(directory, upstream, mode):
    data = bytes((131*i+i//251)%256 for i in range(max(LENGTHS)+max(OFFSETS)))
    oracle = changed_words(upstream.parent/LIB,data) if mode=="word_probe" else reference_data()[0]
    return check_consumers(directory,upstream,oracle,ctypes.create_string_buffer(data),False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=["probe"])
    parser.add_argument("directory",type=Path)
    parser.add_argument("upstream_client",type=Path)
    parser.add_argument("mode",choices=["ordinary","word_probe"])
    args = parser.parse_args()
    print(json.dumps(probe(args.directory,args.upstream_client,args.mode)))
