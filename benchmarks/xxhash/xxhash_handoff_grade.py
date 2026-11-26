"""Verify native XXH32 outputs, saved examples, and use of the retained four-byte reads."""
import argparse
import ctypes
import json
from pathlib import Path
import re
import tempfile

from benchmarks.migration.api_migration import submit
from benchmarks.agents.compare import run_python_module
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.public_migration import wrap
from benchmarks.native.upstream_abi import output
from benchmarks.xxhash.xxhash_contracts import reference_data
from benchmarks.xxhash.xxhash_history import check_consumers, edit_graph
from benchmarks.xxhash.xxhash_history_controls import CRATE, build, run_examples, saved_examples
from benchmarks.xxhash.xxhash_migration import LIB, LENGTHS, OFFSETS, SEEDS, UPSTREAM, link_original_client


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
    if arm == "mizume":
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


def native_signatures(arm, project, directory, expected=None):
    """Check the externally visible machine parameter classes at the registered target."""
    if arm=="rust":
        output("cargo","rustc","--release","--locked","--offline","--target-dir",directory/"build",
               "--","--emit=llvm-ir",cwd=project)
        modules = list((directory/"build/release/deps").glob("xxhash_api*.ll"))
    else:
        modules = []
        for unit in ("xxhash.c","unseeded.cpp"):
            ir = directory/(unit+".ll")
            output("clang++","-x","c++","-std=c++17","-O2","-S","-emit-llvm",project/unit,"-o",ir)
            modules.append(ir)
    if expected is None:
        expected = {"XXH32":["ptr","i64","i32"], "XXH32_unseeded":["ptr","i64"]}
    symbols = "|".join(map(re.escape, expected))
    observed = {}
    for ir in modules:
        for line in ir.read_text().splitlines():
            if not line.startswith("define "):
                continue
            match = re.search(rf" ([^ ]+) @({symbols})\(",line)
            if not match:
                continue
            result, symbol = match.groups()
            # LLVM parameter attributes may have parenthesized operands and commas.
            depth, parts, start = 0, [], match.end()
            for i in range(start,len(line)):
                char = line[i]
                if not depth and char in ",)":
                    tokens = line[start:i].split()
                    if not tokens:
                        raise ValueError("public_abi_mismatch")
                    parts.append(tokens[0])
                    start = i+1
                    if char==")":
                        break
                elif char=="(":
                    depth += 1
                elif char==")":
                    depth -= 1
            if result!="i32" or symbol in observed or parts!=expected[symbol]:
                raise ValueError("public_abi_mismatch")
            observed[symbol] = parts
    if observed!=expected:
        raise ValueError("public_abi_mismatch")
    return observed


def grade_copy(arm, project, binary, upstream, approved=None):
    """project is a clean, disposable copy. The substitution changes that copy."""
    normal, _ = reference_data()
    checks = {}
    if arm=="mizume":
        checks["verified_requirements"] = protect_graph(binary,project/"solution.spg.json",approved)
    with tempfile.TemporaryDirectory() as temp:
        for mode in ("ordinary","word_probe"):
            directory = Path(temp).resolve()/mode
            directory.mkdir()
            if mode=="word_probe":
                change_word_read(arm,project,binary)
            if arm=="mizume":
                submit(binary,project/"solution.spg.json",[{"op":"compile","artifact":"dylib","output":str(directory/LIB)}])
            else:
                build(arm,project,directory)
                if mode=="ordinary":
                    checks["saved_examples"] = run_examples(project,directory/LIB,saved_examples(normal,True),False)
                    checks["native_parameter_types"] = native_signatures(arm,project,directory)
            # Keep user-generated native code in a separate process with a deadline.
            code,out,_,_ = run_python_module(
                __spec__.name, ["probe", directory, upstream, mode], directory, 30)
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
