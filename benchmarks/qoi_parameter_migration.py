"""Calibrate a type migration against header bytes produced by the released QOI implementation."""

import argparse
import ctypes
import json
from pathlib import Path
import platform
import re
import subprocess
import tempfile
from time import monotonic
from urllib.parse import unquote, urlparse

from api_migration import GraphEdits, ROOT, submit
from literal_repair_replay import call
from lsp_query import query
from migration_transport import rpc_request


QOI_COMMIT = "ffb2d2cb74a1de60819b21b939f7209aa53e91c1"
ATTRIBUTES = ("width", "height", "channels", "colorspace")
HEADER_LENGTH = 14
QOI_ORACLE = r'''
#define QOI_IMPLEMENTATION
#define QOI_NO_STDIO
#include "qoi.h"

int read_qoi_header(int width, int height, int channels, int colorspace,
                    unsigned char output[14]) {
    if (width < 1 || width > 1024 || height < 1 || height > 64 ||
        (channels != 3 && channels != 4) || (colorspace != 0 && colorspace != 1)) {
        return 0;
    }
    size_t bytes = (size_t)width * (size_t)height * (size_t)channels;
    unsigned char *pixels = calloc(bytes, 1);
    if (!pixels) return 0;
    qoi_desc format = {(unsigned)width, (unsigned)height,
                       (unsigned char)channels, (unsigned char)colorspace};
    int written = 0;
    void *image = qoi_encode(pixels, &format, &written);
    free(pixels);
    if (!image) return 0;
    if (written >= 14) memcpy(output, image, 14);
    free(image);
    return written >= 14;
}
'''
SOURCE_BODY = {
    "rust": '''
    let [w0, w1, w2, w3] = width.to_be_bytes();
    let [h0, h1, h2, h3] = height.to_be_bytes();
    let header = [b'q', b'o', b'i', b'f', w0, w1, w2, w3, h0, h1, h2, h3, channels as u8, colorspace as u8];
    header.get(position as usize).map_or(-1, |&byte| i32::from(byte))
''',
    "cpp": '''
    const auto byte = [](int n, int shift) { return static_cast<int>(static_cast<unsigned>(n) >> shift & 255); };
    const int header[] = {'q','o','i','f',byte(width,24),byte(width,16),byte(width,8),byte(width,0),
                          byte(height,24),byte(height,16),byte(height,8),byte(height,0),channels,colorspace};
    return position >= 0 && position < 14 ? header[position] : -1;
''',
}


def command(args, directory):
    answer = subprocess.run(args, cwd=directory, capture_output=True, timeout=90, check=False)
    if answer.returncode:
        raise RuntimeError(f"{args[0]} failed: {answer.stderr.decode(errors='replace')}")
    return answer.stdout


def reference_headers(repository, directory, cases):
    source = directory / "qoi.h"
    source.write_bytes(command(["git", "-C", repository, "show", f"{QOI_COMMIT}:qoi.h"], directory))
    probe = directory / "qoi_probe.c"
    probe.write_text(QOI_ORACLE)
    artifact = directory / "qoi_reference.dylib"
    command(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-dynamiclib", probe, "-o", artifact],
            directory)
    header = ctypes.CDLL(str(artifact)).read_qoi_header
    header.argtypes = [ctypes.c_int] * len(ATTRIBUTES) + [ctypes.POINTER(ctypes.c_ubyte)]
    header.restype = ctypes.c_int
    observations = {}
    for name, settings in cases.items():
        result = (ctypes.c_ubyte * HEADER_LENGTH)()
        if header(*settings, result) != 1:
            raise ValueError(f"the fixed QOI implementation declined the valid case {name}")
        observations[name] = bytes(result)
    return observations


def work_items(migrated, untouched, shadows=3):
    groups = {"selected": migrated, "untouched": untouched, "shadows": shadows}
    data = {}
    for group, count in groups.items():
        for index in range(count):
            serial = len(data)
            data[f"{group}_{index:04d}"] = (1 + (37 * serial + 331) % 263, 1 + serial % 7,
                                            3 + serial % 2, (serial // 2) % 2)
    return data


def kind_of(name):
    return name.split("_", 1)[0]


def read_header_field(graph, name):
    position, width, height, channels, colorspace = params = graph.parameters(("position", *ATTRIBUTES))
    read, integer, binary = graph.read, graph.integer, graph.binary

    def byte_at(binding, shift):
        def shifted(offset):
            return binary("logical_shift_right", read(binding), integer(offset))

        if shift == 24:
            return shifted(24)
        complete_bytes = binary("multiply", shifted(shift + 8), integer(256))
        return binary("subtract", shifted(shift), complete_bytes)

    value = graph.node("let", name="value", ty="i32", value=integer(-1))
    statements = [value]
    values = [*(integer(byte) for byte in b"qoif"),
              *(byte_at(binding, shift) for binding in (width, height) for shift in (24, 16, 8, 0)),
              read(channels), read(colorspace)]
    for index, member in enumerate(values):
        change = graph.node("set", binding=value, value=member)
        statements.append(graph.node("if", condition=binary("equal", read(position), integer(index)),
                                     then_block=graph.node("block", statements=[change]),
                                     else_block=graph.node("block", statements=[])))
    return graph.node("function", name=name, params=params, returns="i32", result=read(value),
                      body=graph.node("block", statements=statements))


def make_graph(binary, project, cases, expected):
    edits = GraphEdits()
    legacy = read_header_field(edits, "header_field")
    shadow = read_header_field(edits, "header_field")
    edits.node("module", name="codec", functions=[legacy], exports=[legacy])
    edits.node("module", name="alternate", functions=[shadow], exports=[shadow])
    fields = [edits.node("record_field", name=attribute, ty="i32") for attribute in ATTRIBUTES]
    record = edits.node("record_type",name="ImageSpec",fields=fields)
    old_export = edits.node("c_export", symbol="qoi_legacy_byte", function=legacy, arity=5)
    sample = next(iter(cases))
    for position in range(HEADER_LENGTH):
        # Existing C boundary and direct examples share inputs and results.
        for boundary in (legacy, old_export):
            edits.node("requirement", statement=f"Keep legacy header byte {position}",
                       targets=[boundary], inputs=[position, *cases[sample]],
                       expected_result=expected[sample][position], retained=True)
    callers = {}
    selected = None
    for group in ("selected", "untouched", "shadows"):
        owned = []
        for name, settings in cases.items():
            if kind_of(name) != group:
                continue
            position, = edits.parameters(("position",))
            target = shadow if group == "shadows" else legacy
            args = [edits.read(position), *(edits.integer(value) for value in settings)]
            invocation = edits.node("call", function=target, args=args)
            function = edits.function(name, [position], invocation)
            owned.append(function)
            callers[name] = (invocation, target, args)
            edits.node("c_export", symbol=name, function=function, arity=1)
        module = edits.node("module", name=group, functions=owned, exports=owned)
        if group == "selected":
            selected = module
    edits.commit(binary, project)
    return {"legacy":legacy,"record":record,"fields":fields,"module":selected,"callers":callers}


def compare_image(artifact, cases, expected, typed=False):
    image = ctypes.CDLL(str(artifact))
    missed = []
    for name, expected_bytes in expected.items():
        function = getattr(image,name)
        function.argtypes = [ctypes.c_int]
        function.restype = ctypes.c_int
        for position, value in enumerate(expected_bytes):
            if function(position) != value:
                missed.append((name,position))
    legacy = image.qoi_legacy_byte
    legacy.argtypes = [ctypes.c_int] * (1 + len(ATTRIBUTES))
    legacy.restype = ctypes.c_int
    for name, settings in cases.items():
        for position, pattern in enumerate(expected[name]):
            if legacy(position,*settings) != pattern:
                missed.append(("legacy",position))
    result = {"checks_per_entry":len(expected)*HEADER_LENGTH,"mismatched":len(missed),
              **({"first_mismatch":missed[0]} if missed else {})}
    if typed:
        observe = image.qoi_typed_byte
        observe.argtypes = [ctypes.c_int] * (1 + len(ATTRIBUTES))
        observe.restype = ctypes.c_int
        result["typed_mismatches"] = sum(observe(position,*settings) != value
                                         for name,settings in cases.items()
                                         for position,value in enumerate(expected[name]))
    return result


def install_typed_client(binary, project, binding, function):
    """Take nominal fields from the independent caller's contract, regardless of the migration map."""
    state = json.loads(project.read_bytes())
    edits = GraphEdits(state["revision"],state["next_id"])
    position, *arguments = edits.parameters(("position", *ATTRIBUTES))
    declared = {state["nodes"][str(field)]["name"]:field for field in binding["fields"]}
    fields = [dict(field=declared[name],value=edits.read(arg)) for name,arg in zip(ATTRIBUTES,arguments,strict=True)]
    value = edits.node("record_value",record=binding["record"],fields=fields)
    callsite = edits.node("call",function=function,args=[edits.read(position),value])
    client = edits.function("typed_client",[position,*arguments],callsite)
    edits.node("module",name="independent",functions=[client],exports=[client])
    edits.node("c_export",symbol="qoi_typed_byte",function=client,arity=5)
    edits.commit(binary,project)


def apply_migration(binary, folder, cases, expected):
    folder.mkdir()
    project = folder / "qoi.spg.json"
    binding = make_graph(binary,project,cases,expected)
    base_snapshot = project.read_bytes()
    original = folder / "original.dylib"
    submit(binary,project,[dict(op="compile",artifact="dylib",output=str(original))])
    old = compare_image(original,cases,expected)
    if old["mismatched"]:
        raise ValueError(f"the original graph disagrees with QOI: {old}")
    edit = dict(op="pack_parameters",function=binding["legacy"],variant="header_field_with_spec",name="spec",
                pack=dict(record=binding["record"],start=1,fields=binding["fields"]),caller_modules=[binding["module"]],
                retain_delegation="Preserve the public scalar arguments and their fields",inherit_examples=True)
    args = {"revision":1,"verify":True,"edits":[edit]}
    started = monotonic()
    reply, result = call(binary,project,"apply",args)
    elapsed = monotonic() - started
    if reply["isError"]:
        raise ValueError(result)
    receipt, = result["refactorings"]
    after = json.loads(project.read_bytes())["nodes"]
    for name, (site,target,passed) in binding["callers"].items():
        callsite = after[str(site)]
        if kind_of(name) == "selected":
            if callsite["function"] != receipt["variant"] or callsite["args"][0] != passed[0]:
                raise ValueError(f"migrated the wrong call arguments for {name}")
            packed = after[str(callsite["args"][1])]
            if any(after_field != {"field":field,"value":argument}
                   for after_field,field,argument in zip(packed["fields"],binding["fields"],passed[1:],strict=True)):
                raise ValueError(f"selected the wrong field association for {name}")
        elif (callsite["function"],callsite["args"]) != (target,passed):
            raise ValueError(f"changed the unselected call {name}")
    wrapper = after[str(after[str(binding["legacy"])]["result"])]
    record_value_id = wrapper["args"][1]
    record_value = after[str(record_value_id)]
    fields = [dict(member) for member in record_value["fields"]]
    fields[0]["value"], fields[1]["value"] = fields[1]["value"], fields[0]["value"]
    before = project.read_bytes()
    mutation = dict(op="replace",id=record_value_id,node=dict(record_value,fields=fields))
    response, refusal = call(binary,project,"apply",dict(revision=2,edits=[mutation]))
    refused = refusal["diagnostics"][0]["code"] if response["isError"] else None
    if refused != "delegation_mismatch" or project.read_bytes() != before:
        raise ValueError("the retained packing rule accepted the same-typed field swap")
    install_typed_client(binary,project,binding,receipt["variant"])
    candidate = folder / "candidate.dylib"
    submit(binary,project,[dict(op="compile",artifact="dylib",output=str(candidate))])
    new = compare_image(candidate,cases,expected,typed=True)
    if new["mismatched"] or new["typed_mismatches"]:
        raise ValueError(f"the candidate disagrees with the reference: {new}")

    alternate = folder / "wrong-map.spg.json"
    alternate.write_bytes(base_snapshot)
    width,height,*tail = binding["fields"]
    wrong_pack = dict(edit["pack"],fields=[height,width,*tail])
    response, internally_consistent = call(binary,alternate,"apply",dict(args,edits=[dict(edit,pack=wrong_pack)]))
    if response["isError"]:
        raise ValueError(internally_consistent)
    install_typed_client(binary,alternate,binding,internally_consistent["refactorings"][0]["variant"])
    damaged = folder / "wrong-map.dylib"
    submit(binary,alternate,[dict(op="compile",artifact="dylib",output=str(damaged))])
    map_fault = compare_image(damaged,cases,expected,typed=True)
    if map_fault["mismatched"] or not map_fault["typed_mismatches"]:
        raise ValueError(f"the independent typed client did not distinguish the selected semantics: {map_fault}")
    return {"structural_edits":1,"mcp_request_bytes":len(rpc_request("apply",args)),
            "apply_seconds":round(elapsed,6),"native_requirements":len(result["verified_requirements"]),
            "receipt":receipt,"reference":new,"wrong_field_static_diagnostic":refused,
            "wrong_initial_map":map_fault}


def model_source(arm, module, typed=False, swap=False):
    if arm == "rust":
        scalar = "pub fn header_field(position: i32, width: i32, height: i32, channels: i32, colorspace: i32) -> i32"
        raw = f"{scalar} {{\n{SOURCE_BODY[arm]}}}\n"
        if not typed:
            return raw
        fields = ", ".join(f"pub {name}: i32" for name in ATTRIBUTES)
        names = ", ".join(ATTRIBUTES)
        forwarded = "width: height, height: width, channels, colorspace" if swap else names
        return (f"pub struct ImageSpec {{ {fields} }}\n"
                f"pub fn header_field_with_spec(position: i32, ImageSpec {{ {names} }}: ImageSpec) -> i32 {{\n"
                f"{SOURCE_BODY[arm]}}}\n"
                f"{scalar} {{ header_field_with_spec(position, ImageSpec {{ {forwarded} }}) }}\n")
    declaration = "inline int header_field(int position, int width, int height, int channels, int colorspace)"
    implementation = f"{declaration} {{\n{SOURCE_BODY[arm]}}}\n"
    if typed:
        fields = "; ".join(f"int {name}" for name in ATTRIBUTES)
        destructure = ", ".join(ATTRIBUTES)
        arguments = ("height", "width", "channels", "colorspace") if swap else ATTRIBUTES
        forwarded = ", ".join(f".{field} = {value}" for field,value in zip(ATTRIBUTES,arguments,strict=True))
        implementation = (f"struct ImageSpec {{ {fields}; }};\n"
                          f"inline int header_field_with_spec(int position, ImageSpec spec) {{\n"
                          f"    const auto [{destructure}] = spec;\n{SOURCE_BODY[arm]}}}\n"
                          f"{declaration} {{ return header_field_with_spec(position, ImageSpec {{ {forwarded} }}); }}\n")
    return f"#pragma once\nnamespace {module} {{\n{implementation}}}\n"


def make_source_project(arm, project, cases):
    project.mkdir()
    rust = arm == "rust"
    source = project / "src" if rust else project
    if rust:
        source.mkdir()
        (project/"Cargo.toml").write_text('[package]\nname = "qoi_calibration"\nversion = "0.1.0"\nedition = "2024"\n')
    for module in ("codec", "alternate"):
        (source / f"{module}.{'rs' if rust else 'hpp'}").write_text(model_source(arm,module))
    outputs = []
    rust_mods = "mod codec;\nmod alternate;\nmod selected;\nmod untouched;\nmod shadows;\n"
    c_export = f'extern "C" int qoi_legacy_byte(int position, {", ".join(f"int {n}" for n in ATTRIBUTES)}) {{\n'
    rust_export = f'#[unsafe(no_mangle)]\npub extern "C" fn qoi_legacy_byte(position: i32, {", ".join(f"{n}: i32" for n in ATTRIBUTES)}) -> i32 {{\n'
    all_args = ", ".join(("position", *ATTRIBUTES))
    entry = source / ("lib.rs" if rust else "legacy.cpp")
    entry.write_text((rust_mods + rust_export + f"    codec::header_field({all_args})\n}}\n") if rust else
                     ('#include "codec.hpp"\n' + c_export + f"    return codec::header_field({all_args});\n}}\n"))
    outputs.append(entry)
    for group in ("selected", "untouched", "shadows"):
        owner = "alternate" if group == "shadows" else "codec"
        path = source / f"{group}.{'rs' if rust else 'cpp'}"
        program = [f"use crate::{owner};\n" if rust else f'#include "{owner}.hpp"\n']
        for name, values in cases.items():
            if kind_of(name) != group:
                continue
            params = ", ".join(map(str, values))
            invoke = f"{owner}::header_field(position, {params})"
            if rust:
                program.append(f'#[unsafe(no_mangle)]\npub extern "C" fn {name}(position: i32) -> i32 {{\n    {invoke}\n}}\n')
            else:
                program.append(f'extern "C" int {name}(int position) {{\n    return {invoke};\n}}\n')
        path.write_text("".join(program))
        outputs.append(path)
    if not rust:
        database = [{"directory":str(project),"file":str(path),
                     "arguments":["clang++","-std=c++20","-c",str(path)]} for path in outputs]
        (project/"compile_commands.json").write_text(json.dumps(database))
    return source / ("codec.rs" if rust else "codec.hpp"), outputs


def source_binary(arm, project, inputs, name):
    artifact = project / f"{name}.dylib"
    if arm == "rust":
        cmd = ["rustc","--edition=2024","--crate-type=cdylib","-O","-Dwarnings",inputs[0],"-o",artifact]
    else:
        cmd = ["clang++","-std=c++20","-dynamiclib","-O2","-Wall","-Wextra","-Werror",*inputs,"-o",artifact]
    command(cmd,project)
    return artifact


def add_source_typed_client(arm, entry):
    if arm == "rust":
        params = ", ".join(f"{name}: i32" for name in ATTRIBUTES)
        fields = ", ".join(ATTRIBUTES)
        body = (f'\n#[unsafe(no_mangle)]\npub extern "C" fn qoi_typed_byte(position: i32, {params}) -> i32 {{\n'
                f"    codec::header_field_with_spec(position, codec::ImageSpec {{ {fields} }})\n}}\n")
    else:
        params = ", ".join(f"int {name}" for name in ATTRIBUTES)
        fields = ", ".join(f".{name} = {name}" for name in ATTRIBUTES)
        body = (f'\nextern "C" int qoi_typed_byte(int position, {params}) {{\n'
                f"    return codec::header_field_with_spec(position, codec::ImageSpec {{ {fields} }});\n}}\n")
    with entry.open("a") as stream:
        stream.write(body)


def apply_references(arm, source, selected_locations):
    text = source.read_text().splitlines(keepends=True)
    pattern = re.compile(r"header_field\(position, (\d+), (\d+), (\d+), (\d+)\)")
    for line, character in sorted(selected_locations,reverse=True):
        match = pattern.match(text[line],character)
        if not match:
            raise ValueError(f"reference outside a supported fixture call in {source.name}:{line+1}")
        if arm == "rust":
            members = ", ".join(f"{name}: {value}" for name,value in zip(ATTRIBUTES,match.groups()))
        else:
            members = ", ".join(f".{name} = {value}" for name,value in zip(ATTRIBUTES,match.groups()))
        invoke = f"header_field_with_spec(position, codec::ImageSpec {{ {members} }})"
        text[line] = text[line][:character] + invoke + text[line][match.end():]
    source.write_text("".join(text))


def source_migration(arm, server, project, cases, expected, selected, untouched):
    codec, inputs = make_source_project(arm,project,cases)
    baseline = compare_image(source_binary(arm,project,inputs,"original"),cases,expected)
    if baseline["mismatched"]:
        raise ValueError(f"{arm} baseline disagrees with QOI: {baseline}")
    text = codec.read_text()
    offset = text.index("header_field(")
    line = text.count("\n",0,offset)
    character = offset - text.rfind("\n",0,offset) - 1
    started = monotonic()
    references = query(project,codec,server,"references",line,character,
                       minimum=selected+untouched+2,open_files=inputs)
    discovery = monotonic() - started
    locations = {}
    for reference in references:
        location = Path(unquote(urlparse(reference["uri"]).path))
        start = reference["range"]["start"]
        locations.setdefault(location,set()).add((start["line"],start["character"]))
    scoped, remaining, shadow = inputs[1:]
    if (len(locations.get(scoped,set())) != selected or len(locations.get(remaining,set())) != untouched
            or shadow in locations or len(locations.get(inputs[0],set())) != 1):
        raise ValueError(f"{arm} language server returned the wrong scoped reference counts")
    old_other = {path:path.read_bytes() for path in (remaining,shadow,inputs[0])}
    codec.write_text(model_source(arm,"codec",typed=True))
    apply_references(arm,scoped,locations[scoped])
    if any(path.read_bytes()!=original for path,original in old_other.items()):
        raise ValueError(f"{arm} changed a caller outside the selected scope")
    add_source_typed_client(arm,inputs[0])
    current = compare_image(source_binary(arm,project,inputs,"candidate"),cases,expected,typed=True)
    if current["mismatched"] or current["typed_mismatches"]:
        raise ValueError(f"{arm} candidate disagrees with QOI: {current}")
    codec.write_text(model_source(arm,"codec",typed=True,swap=True))
    fault = compare_image(source_binary(arm,project,inputs,"fault"),cases,expected,typed=True)
    if fault["mismatched"] == 0 or fault["typed_mismatches"] != 0:
        raise ValueError(f"{arm} client did not detect a same-typed field swap")
    return {"server":command([server,"--version"],project).decode().splitlines()[0],
            "reference_seconds":round(discovery,6),"selected_calls":selected,"untouched_calls":untouched,
            "wrong_field_compiled":True,"wrong_field_mismatches":fault["mismatched"],"reference":current}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT / "target/release/coctra")
    parser.add_argument("--sizes",type=int,nargs="+",default=[8,64,200])
    parser.add_argument("--rust-analyzer")
    parser.add_argument("--clangd")
    opts = parser.parse_args()
    if min(opts.sizes) < 1:
        parser.error("every cohort needs a migrated caller")
    data = {"qoi_commit":QOI_COMMIT,"machine":platform.machine(),"cohorts":[]}
    with tempfile.TemporaryDirectory(prefix="coctra-qoi-migration-") as directory:
        root = Path(directory).resolve()
        for count in opts.sizes:
            cohort = root / str(count)
            cohort.mkdir()
            others = max(3,count//4)
            cases = work_items(count,others)
            expected = reference_headers(opts.repository.resolve(),cohort,cases)
            outcomes = {"selected":count,"all_callers":len(cases),
                        "coctra":apply_migration(opts.binary.resolve(),cohort/"graph",cases,expected)}
            for arm, server in (("rust",opts.rust_analyzer),("cpp",opts.clangd)):
                if server:
                    outcomes[arm] = source_migration(arm,server,cohort/arm,cases,expected,count,others)
            data["cohorts"].append(outcomes)
    print(json.dumps(data,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
