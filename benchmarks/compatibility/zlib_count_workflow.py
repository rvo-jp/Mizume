"""Publish and evolve a Mizume API backed by three released zlib versions."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.recovery.draft_recovery import exchange
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.native.native_example_batch_trials import semantic_snapshot
from benchmarks.compatibility.zlib_count_contract import FILL, GUARD, RELEASES, bind, build, command, fixtures


LEGACY = "decode_stream"
DETAIL = "decode_consumed"
COUNTS = "decode_counts"
C_PARAMS = ["mutable_u8_bytes", "const_u8_bytes"]
GRAPH_PARAMS = [("out", "byte_output"), ("input", "byte_view")]
REFERENCE_FUNCTION = "mizume_reference_uncompress2"
REFERENCE_ADAPTER = r'''
#include <stddef.h>
#include <stdint.h>
#include "zlib.h"

_Static_assert(sizeof(uLong) == sizeof(size_t), "zlib length width");
int32_t mizume_reference_uncompress2(uint8_t *output, size_t *written,
                                     const uint8_t *input, size_t *consumed) {
    uLongf output_length = *written;
    uLong input_length = *consumed;
    int result = uncompress2(output, &output_length, input, &input_length);
    *written = output_length;
    *consumed = input_length;
    return result;
}
'''


def archive(directory, version, assets):
    path = assets / f"{version}.a"
    command(["libtool", "-static", "-D", "-o", path, directory / "libz.a"], directory)
    digest = sha256(path.read_bytes()).hexdigest()
    installed = assets / f"{digest}.a"
    path.rename(installed)
    return digest, installed


def decode_import(symbol, digest, record, returned, written, consumed=None):
    lengths = [{"parameter": 0, "field": written}]
    if consumed is not None:
        lengths.append({"parameter": 1, "field": consumed})
    return dict(kind="c_import", symbol=symbol, archive=digest, non_null_empty=[0],
                signature=dict(params=C_PARAMS, returns="i32"),
                result=dict(record=record, returned=returned, lengths=lengths))


def from_c_header(header, declaration, identifier=None):
    spec = {key:declaration[key] for key in ("symbol","archive","result","non_null_empty")}
    spec["arguments"] = [
        {"kind":"bytes","address":0,"length":1},
        {"kind":"bytes","address":2,"length":3},
    ]
    if identifier is not None:
        spec["id"] = identifier
    return {"op":"import_c_header","header":header,"imports":[spec]}


def parameters(edits):
    return [edits.node("parameter", name=name, ty=ty) for name, ty in GRAPH_PARAMS]


def project(edits, record_function, field, name, returns):
    args = parameters(edits)
    value = edits.node("call", function=record_function, args=[edits.read(arg) for arg in args])
    projection = edits.node("record_get", value=value, field=field)
    function = edits.node("function", name=name, params=args, returns=returns,
                          body=edits.node("block", statements=[]), result=projection)
    boundary = edits.node("c_export", symbol=name, function=function,
                          signature=dict(params=C_PARAMS, returns=returns))
    policy = edits.node("requirement", statement=f"Publish only the selected field through {name}",
                        targets=[boundary], retained=True, delegation=dict(function=record_function, field=field))
    return function, boundary, projection, value, policy


def input_fixture(case):
    plain, payload, tail, capacity = case
    wanted = plain[:capacity] + FILL * max(0, capacity - len(plain))
    return [
        {"output": {"initial": list(FILL * capacity), "expected": list(wanted)}},
        list(payload + tail),
    ]


def request(binary, graph, name, args):
    wire, events, reports = exchange(binary, graph, [(name, args)])
    return events[0]["result"], reports[0], wire["request_bytes"]


def publish(binary, graph, revision, edits, name, reference=None):
    args = dict(revision=revision, edits=edits, artifact="dylib", output=name)
    if reference is not None:
        args["preserve_from"] = reference
    outcome, result, byte_count = request(binary, graph, "deliver", args)
    if outcome["isError"] or result["artifact"]["status"] != "published":
        raise ValueError((name, result))
    return result, byte_count


def checkpoint(graph, message):
    git(graph.parent, "add", "--", graph.name)
    git(graph.parent, "commit", "--quiet", "-m", message)
    return git(graph.parent, "rev-parse", "HEAD").stdout.strip()


def approve_detail_reference(binary, directory, release):
    started = monotonic()
    assets = Path(os.environ["MIZUME_NATIVE_ARCHIVES"])
    with TemporaryDirectory(prefix="mizume-zlib-reference-") as tmp:
        work = Path(tmp).resolve()
        c_source = work / "reference.c"
        c_source.write_text(REFERENCE_ADAPTER)
        compiled = work / "reference.o"
        command(["clang","-std=c17","-O2","-Wall","-Wextra","-Werror","-I",release["source"],
                 "-c",c_source,"-o",compiled],work)
        library = work / "reference.a"
        command(["libtool","-static","-D","-o",library,compiled,release["archive"]],work)
        checksum = sha256(library.read_bytes()).hexdigest()
        shutil.copyfile(library,assets / f"{checksum}.a")
    graph = directory / "approved-reference.spg.json"
    edits = GraphEdits()
    observed = {name:edits.node("record_field",name=name,ty=ty)
                for name,ty in (("consumed","size"),("status","i32"),("written","size"))}
    record = edits.node("record_type",name="ApprovedDecode",fields=list(observed.values()))
    declaration = decode_import(REFERENCE_FUNCTION,checksum,record,observed["status"],observed["written"],observed["consumed"])
    imported = edits.node(**declaration)
    arguments = parameters(edits)
    value = edits.node("unsafe_c_call", **{"import":imported,"args":[edits.read(parameter) for parameter in arguments]})
    function = edits.node("function",name="decode",params=arguments,returns={"record":record},
                          body=edits.node("block",statements=[]),result=value)
    edits.node("module",name="reference",functions=[function],exports=[function])
    edits.commit(binary,graph)
    version = checkpoint(graph,"Approve the independently bound zlib detailed reference")
    return {"commit":version,"file":graph.name,"function":function,"fields":observed,"archive":checksum,
            "setup_seconds":round(monotonic()-started,6)}


def check_header(binary, graph, release, name):
    reply, result = call(binary, graph, "build", dict(artifact="c_import_header", output=name))
    if reply["isError"]:
        raise ValueError(result)
    header = graph.parent / name
    for compiler, standard, language in (("clang", "c17", "c"), ("clang++", "c++17", "c++")):
        command([compiler, f"-std={standard}", "-fsyntax-only", "-x", language,
                 "-include", release / "zlib.h", "-include", header, os.devnull], graph.parent)
    return sha256(header.read_bytes()).hexdigest()


def grade(image, cases, observed, details, wrong_field=False):
    library = ctypes.CDLL(str(image))
    symbols = {LEGACY: ctypes.c_int}
    if details:
        symbols[DETAIL] = ctypes.c_size_t
    elif hasattr(library, DETAIL):
        raise ValueError("the additional entry point is already exported")
    results = {}
    for symbol, result_type in symbols.items():
        function = getattr(library, symbol)
        function.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
        function.restype = result_type
        total = 0
        failures = 0
        for (_, payload, tail, capacity), (status, written, consumed, expected_hash) in zip(cases, observed, strict=True):
            source = payload + tail
            incoming = (ctypes.c_ubyte * len(source)).from_buffer_copy(source)
            initial = GUARD + FILL * capacity + GUARD
            target = (ctypes.c_ubyte * len(initial)).from_buffer_copy(initial)
            wanted = status if symbol == LEGACY else consumed
            pointers = [ctypes.byref(target, len(GUARD))]
            if capacity == 0:
                pointers.append(None)
            for pointer in pointers:
                actual = function(pointer, capacity, incoming, len(source))
                body = bytes(target)
                expected = written if wrong_field and symbol == DETAIL else wanted
                if (actual != expected or bytes(incoming) != source
                        or body[:len(GUARD)] != GUARD or body[-len(GUARD):] != GUARD
                        or sha256(body[len(GUARD):-len(GUARD)]).hexdigest() != expected_hash):
                    raise ValueError(f"the native client disagreed with {symbol}")
                failures += actual != wanted
                total += 1
        results[symbol] = dict(passed=total-failures, failed=failures)
    return results


def grade_counts(image, cases, observed, swapped=False, *, symbol=COUNTS):
    library = ctypes.CDLL(str(image))
    function = getattr(library, symbol)
    count = ctypes.c_size_t
    pointer = ctypes.POINTER(count)
    function.argtypes = (ctypes.c_void_p, pointer, ctypes.c_void_p, pointer)
    function.restype = ctypes.c_int32
    passed = 0
    failed = 0
    for (_, payload, tail, capacity), expected in zip(cases, observed, strict=True):
        source = payload + tail
        incoming = (ctypes.c_ubyte * len(source)).from_buffer_copy(source)
        initial = GUARD + FILL * capacity + GUARD
        target = (ctypes.c_ubyte * len(initial)).from_buffer_copy(initial)
        addresses = [ctypes.byref(target, len(GUARD))]
        if capacity == 0:
            addresses.append(None)
        for address in addresses:
            written, consumed = count(capacity), count(len(source))
            status = function(address, ctypes.byref(written), incoming, ctypes.byref(consumed))
            body = bytes(target)
            digest = sha256(body[len(GUARD):-len(GUARD)]).hexdigest()
            actual = (status, written.value, consumed.value, digest)
            if swapped:
                expected_status, expected_written, expected_consumed, expected_digest = expected
                wanted = (expected_status, expected_consumed, expected_written, expected_digest)
            else:
                wanted = expected
            if actual != wanted:
                raise ValueError("a C client observed an incorrect result or counted length")
            if bytes(incoming) != source or body[:len(GUARD)] != GUARD or body[-len(GUARD):] != GUARD:
                raise ValueError("a counted decode changed the input or a guard byte")
            passed += actual == expected
            failed += actual != expected
    return {symbol: {"passed": passed, "failed": failed}}


def cpp_control(symbol, details, field, counted):
    length = "z_size_t" if symbol.endswith("_z") else "uLong"
    source_argument = "&used" if details else "used"
    text = f'''
#include "zlib.h"
#include <cstddef>
#include <cstdint>
struct Result {{ int status; std::size_t written; std::size_t consumed; }};
static Result decode(uint8_t *out, std::size_t capacity, const uint8_t *in, std::size_t total) {{
    uint8_t empty = 0;
    if (!out && capacity == 0) out = &empty;
    {length} written = capacity;
    {length} used = total;
    auto status = {symbol}(out, &written, in, {source_argument});
    return {{status, written, used}};
}}
extern "C" int32_t {LEGACY}(uint8_t *out, std::size_t capacity, const uint8_t *in, std::size_t total) {{
    return decode(out, capacity, in, total).status;
}}
'''
    if details:
        text += f'''
extern "C" std::size_t {DETAIL}(uint8_t *out, std::size_t capacity, const uint8_t *in, std::size_t total) {{
    return decode(out, capacity, in, total).{field};
}}
'''
    if counted:
        first, second = counted
        text += f'''
extern "C" int32_t {COUNTS}(uint8_t *out, std::size_t *capacity, const uint8_t *in, std::size_t *total) {{
    const auto result = decode(out, *capacity, in, *total);
    *capacity = result.{first};
    *total = result.{second};
    return result.status;
}}
'''
    return text


def rust_control(symbol, details, field, counted):
    length = "usize" if symbol.endswith("_z") else "std::ffi::c_ulong"
    input_parameter = "*mut Count" if details else "Count"
    source_argument = "&mut used" if details else "used"
    mutable = "mut " if details else ""
    selection = {"written": 1, "consumed": 2}[field]
    text = f'''
type Count = {length};
unsafe extern "C" {{
    fn {symbol}(out: *mut u8, written: *mut Count, input: *const u8, used: {input_parameter}) -> i32;
}}
unsafe fn decode(mut out: *mut u8, capacity: usize, input: *const u8, total: usize) -> (i32, usize, usize) {{
    let mut empty = 0;
    if out.is_null() && capacity == 0 {{ out = &mut empty; }}
    let mut written = capacity as Count;
    let {mutable}used = total as Count;
    let status = unsafe {{ {symbol}(out, &mut written, input, {source_argument}) }};
    (status, written as usize, used as usize)
}}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {LEGACY}(out: *mut u8, capacity: usize, input: *const u8, total: usize) -> i32 {{
    unsafe {{ decode(out, capacity, input, total).0 }}
}}
'''
    if details:
        text += f'''
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {DETAIL}(out: *mut u8, capacity: usize, input: *const u8, total: usize) -> usize {{
    unsafe {{ decode(out, capacity, input, total).{selection} }}
}}
'''
    if counted:
        first, second = counted
        text += f'''
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {COUNTS}(out: *mut u8, capacity: *mut usize, input: *const u8, total: *mut usize) -> i32 {{
    let (status, written, consumed) = unsafe {{ decode(out, *capacity, input, *total) }};
    unsafe {{ *capacity = {first}; *total = {second}; }}
    status
}}
'''
    return text


def native_control(arm, directory, release, cases, details, wrong_field=False, counted=None):
    directory.mkdir()
    image = directory / "decoder.dylib"
    symbol = release["symbol"]
    field = "written" if wrong_field else "consumed"
    if arm == "cpp":
        path = directory / "decoder.cpp"
        path.write_text(cpp_control(symbol, details, field, counted))
        command(["clang++", "-std=c++17", "-O2", "-dynamiclib", "-I", release["source"],
                 path, release["archive"], "-o", image], directory)
    else:
        path = directory / "decoder.rs"
        path.write_text(rust_control(symbol, details, field, counted))
        command(["rustc", "--edition=2024", "--crate-type", "cdylib", "-O", path,
                 "-C", f"link-arg={release['archive']}", "-o", image], directory)
    results = grade(image, cases, release["observed"], details, wrong_field)
    if counted:
        results.update(grade_counts(image, cases, release["observed"], counted[0] == "consumed"))
    return results


def mizume_versions(binary, directory, versions, cases, automatic_inheritance, public_counts, from_header, approved_oracle):
    first, second, third = versions
    graph = directory / "decode.spg.json"
    e = GraphEdits()
    status = e.node("record_field", name="status", ty="i32")
    written = e.node("record_field", name="written", ty="size")
    record = e.node("record_type", name="DecodeResult", fields=[status, written])
    declaration = decode_import("uncompress", first["digest"], record, status, written)
    imported = e.node(**declaration)
    if from_header:
        e.requests[-1] = from_c_header(first["header"],declaration)
    arguments = parameters(e)
    expression = e.node("unsafe_c_call", **{"import":imported, "args":[e.read(arg) for arg in arguments]})
    decode = e.node("function", name="decode", params=arguments, returns={"record":record},
                    body=e.node("block", statements=[]), result=expression)
    legacy, legacy_c, *_ = project(e, decode, status, LEGACY, "i32")
    module = e.node("module", name="decoder", functions=[decode, legacy], exports=[decode, legacy])
    source_examples = [e.node("requirement", statement="Keep the legacy decode result and output bytes",
                              targets=[legacy_c], expected_result=row[0], inputs=input_fixture(case), retained=True)
                       for case, row in zip(cases, first["observed"], strict=True)]
    e.commit(binary, graph)
    release, wire = publish(binary, graph, 1, [
        dict(op="insert", node=dict(kind="requirement", statement="Publish the initial stream decoder", targets=[legacy_c])),
    ], "first.dylib")
    if len(release["verified_requirements"]) != len(cases):
        raise ValueError("the original API did not verify every retained example")
    results = [{
        "zlib": first["symbol"], "native_examples": len(release["verified_requirements"]),
        "client": grade(directory / "first.dylib", cases, first["observed"], False),
        "header_sha256": check_header(binary, graph, first["source"], "legacy-imports.h"),
        "publication_request_bytes": wire,
    }]
    git(directory, "init", "--quiet")
    approval = checkpoint(graph, "Approve the legacy zlib stream decoder")
    oracle = approve_detail_reference(binary,directory,second) if approved_oracle else None

    snapshot = semantic_snapshot(graph)
    e = GraphEdits(snapshot["revision"], snapshot["next_id"])
    consumed = e.node("record_field", name="consumed", ty="size")
    e.requests.append(dict(op="replace", id=record, node=dict(snapshot["nodes"][str(record)],
                                                            fields=[status, written, consumed])))
    declaration = decode_import(second["symbol"], second["digest"], record, status, written, consumed)
    e.requests.append(from_c_header(second["header"],declaration,imported) if from_header else
                      dict(op="replace",id=imported,node=declaration))
    detail, detail_c, result_id, inner_call, policy = project(e, decode, consumed, DETAIL, "size")
    e.requests.append(dict(op="replace", id=module, node=dict(snapshot["nodes"][str(module)],
                           functions=[decode, legacy, detail], exports=[decode, legacy, detail])))
    if oracle:
        target_fields = {"status":status,"written":written,"consumed":consumed}
        mapping = [dict(reference_field=oracle["fields"][name],field=field) for name,field in target_fields.items()]
        e.requests.append({"op":"inherit_reference_examples","source_entry":legacy_c,"function":decode,
                           "reference_commit":oracle["commit"],"reference_snapshot":oracle["file"],
                           "reference_function":oracle["function"],"legacy_field":oracle["fields"]["status"],
                           "reference_fields":mapping,"statement":"Keep the approved lengths and legacy output bytes"})
    else:
        for source, (code, count, used, _) in zip(source_examples, second["observed"], strict=True):
            values = {str(status):code, str(written):{"size":count}, str(consumed):{"size":used}}
            derived = [(decode, {"record": record, "fields": values})]
            if not automatic_inheritance:
                derived.append((detail_c, {"size": used}))
            for target, expected in derived:
                e.requests.append(dict(op="derive_example", from_requirement=source, function=target,
                                       statement="Keep the observed decode length and output bytes",
                                       inputs=[{"from_input":0}, {"from_input":1}], expected_result=expected, retained=True))
    if automatic_inheritance:
        e.requests.append(dict(op="implement_delegation", requirement=policy, inherit_examples=True))
    edits = e.requests[1:]
    started = monotonic()
    release, wire = publish(binary, graph, e.requests[0]["revision"], edits, "counts.dylib", approval)
    seconds = monotonic() - started
    preservation = release["preservation"]["checks"]
    if (len(release["verified_requirements"]) != 3 * len(cases)
            or preservation["c_abi"]["preserved"] != 1 or preservation["old_examples"]["passed"] != len(cases)):
        raise ValueError("the additional field should preserve the legacy checks and C symbol")
    results.append({
        "zlib": second["symbol"], "native_examples": len(release["verified_requirements"]),
        "derived_examples": 0 if oracle else len(cases) * (1 if automatic_inheritance else 2),
        "publication_edits": len(edits), "publication_request_bytes": wire,
        "publication_seconds":round(seconds,6),
        "old_examples_rechecked": release["preservation"]["checks"]["old_examples"]["passed"],
        "client": grade(directory / "counts.dylib", cases, second["observed"], True),
        "header_sha256": check_header(binary, graph, second["source"], "counts-imports.h"),
    })
    if automatic_inheritance:
        inherited, = [entry for entry in release["refactorings"] if "requirement" in entry and "inherited_examples" in entry]
        if inherited["inherited_examples"] != len(cases) or inherited["requirement"] != policy:
            raise ValueError("the kernel should inherit every distinct record observation")
        results[-1]["inherited_examples"] = inherited["inherited_examples"]
    if oracle:
        captured, = [entry for entry in release["refactorings"] if "reference_function" in entry]
        if (captured["reference_commit"] != oracle["commit"] or captured["observed_examples"] != len(cases)
                or captured["inherited_examples"] != len(cases)):
            raise ValueError("the reference observation must cover every retained example")
        verify_reference_expectations(graph,decode,record,status,written,consumed,cases,second["observed"])
        results[-1]["reference_observations"] = {**captured,"archive":oracle["archive"],
                                                "setup_seconds":oracle["setup_seconds"]}
    approval = checkpoint(graph, "Approve both outputs of the verified stream decoder")
    declaration = decode_import(third["symbol"], third["digest"], record, status, written, consumed)
    edit = from_c_header(third["header"],declaration,imported) if from_header else dict(
        op="replace",id=imported,node=declaration,
    )
    release, wire = publish(binary, graph, release["revision"], [edit], "size.dylib", approval)
    preservation = release["preservation"]["checks"]
    if (len(release["verified_requirements"]) != 3 * len(cases)
            or preservation["c_abi"]["preserved"] != 2
            or preservation["old_examples"]["passed"] != 3 * len(cases)):
        raise ValueError("the final dependency update should preserve both APIs and all retained examples")
    if from_header and release["refactorings"][0]["declared_imports"] != [{"id":imported,"symbol":third["symbol"]}]:
        raise ValueError("the new dependency layout must retain the old binding identity")
    results.append({
        "zlib": third["symbol"], "native_examples": len(release["verified_requirements"]),
        "publication_edits": 1, "publication_request_bytes": wire,
        "old_examples_rechecked": release["preservation"]["checks"]["old_examples"]["passed"],
        "client": grade(directory / "size.dylib", cases, third["observed"], True),
        "header_sha256": check_header(binary, graph, third["source"], "size-imports.h"),
    })
    passing = graph.read_bytes()
    wrong = dict(op="replace", id=result_id, node=dict(kind="record_get", value=inner_call, field=written))
    outcome, blocked, _ = request(binary, graph, "apply", dict(revision=release["revision"], edits=[wrong]))
    first_diagnostic = blocked["diagnostics"][0]
    if (not outcome["isError"] or first_diagnostic["code"] != "delegation_mismatch"
            or first_diagnostic["node"] != policy or graph.read_bytes() != passing):
        raise ValueError("the saved projection must prevent selecting the number of bytes written")
    counted = None
    if public_counts:
        counted = publish_counts(binary, graph, cases, third, decode, record, status, written, consumed,
                                 public_counts)
    return results, first_diagnostic["code"], counted


def verify_reference_expectations(graph, function, record, status, written, consumed, cases, expected):
    notes = [node for node in semantic_snapshot(graph)["nodes"].values()
             if node.get("targets") == [function] and node.get("expected_result") is not None]
    actual = {json.dumps(node["inputs"],sort_keys=True):node["expected_result"] for node in notes}
    independent = {json.dumps(input_fixture(case),sort_keys=True):{"record":record,"fields":{
                       str(status):code,str(written):{"size":output_count},str(consumed):{"size":input_count}}}
                   for case,(code,output_count,input_count,_) in zip(cases,expected,strict=True)}
    if actual != independent or len(notes) != len(independent):
        raise ValueError("captured expectations differ from the independent upstream C probes")


def publish_counts(binary, graph, cases, release, decode, record, status, written, consumed, mode):
    approval = checkpoint(graph, "Approve the dependency update before publishing both lengths")
    snapshot = semantic_snapshot(graph)
    boundary = snapshot["next_id"]
    binding = {"record":record, "returned":status, "lengths":[
        {"parameter":0, "field":written}, {"parameter":1, "field":consumed},
    ]}
    declaration = dict(kind="c_export", symbol=COUNTS, function=decode,
                       signature=dict(params=C_PARAMS, returns="i32"), result=binding)
    edits = [dict(op="insert", node=declaration)]
    if mode == "inherit":
        edits.append(dict(op="inherit_c_examples", id=boundary))
    else:
        for identifier, node in snapshot["nodes"].items():
            expected = node.get("expected_result")
            if node["kind"] == "requirement" and node.get("targets") == [decode] and expected:
                edits.append(dict(op="derive_example", from_requirement=int(identifier), function=boundary,
                                  statement="Keep both exposed length slots and output bytes",
                                  inputs=[{"from_input":0}, {"from_input":1}], expected_result=expected,
                                  retained=True))
    published, wire = publish(binary, graph, snapshot["revision"], edits, "public-counts.dylib", approval)
    if (len(published["verified_requirements"]) != 4 * len(cases)
            or published["preservation"]["checks"]["c_abi"]["preserved"] != 2):
        raise ValueError("the additional C export must verify every recorded case")
    if mode == "inherit" and published["refactorings"][0]["inherited_examples"] != len(cases):
        raise ValueError("the kernel should copy each detailed observation once")
    image = graph.parent / "public-counts.dylib"
    client = grade(image, cases, release["observed"], True)
    client.update(grade_counts(image, cases, release["observed"]))

    approved = checkpoint(graph, "Approve the physical output slots at the new C boundary")
    before = graph.read_bytes()
    incorrect = dict(binding, lengths=[{"parameter":0,"field":consumed},{"parameter":1,"field":written}])
    mutation = dict(op="replace", id=boundary, node=dict(declaration,result=incorrect))
    outcome, refused, _ = request(
        binary, graph, "deliver", dict(revision=published["revision"], artifact="dylib",
                                       output="wrong-counts.dylib", edits=[mutation], preserve_from=approved),
    )
    diagnostic = refused["diagnostics"][0]
    if (not outcome["isError"] or diagnostic["code"] != "release_preservation_failed"
            or graph.read_bytes() != before or graph.with_name("wrong-counts.dylib").exists()):
        raise ValueError("swapping the C lengths must be rejected against the approved observations")
    return {"mode":mode, "native_examples":len(published["verified_requirements"]), "client":client,
            "publication_edits":len(edits), "publication_request_bytes":wire,
            "wrong_count_mapping_rejected":diagnostic["code"]}


def imported_record_wrapper(binary, repository, root):
    version = "v1.2.9"
    source = root / version
    library = build(repository, version, RELEASES[version][0], source, "clang")
    assets = root / "archives"
    assets.mkdir()
    checksum, _ = archive(source, version, assets)
    project = root / "project"
    project.mkdir()
    for name in ("zlib.h", "zconf.h"):
        shutil.copyfile(source / name, project / name)
    graph = project / "decode.spg.json"
    edit = GraphEdits()
    status = edit.node("record_field", name="status", ty="i32")
    written = edit.node("record_field", name="written", ty="size")
    consumed = edit.node("record_field", name="consumed", ty="size")
    record = edit.node("record_type", name="DecodeCounts", fields=[status, written, consumed])
    module = edit.node("module", name="decode", functions=[], exports=[])
    declaration = from_c_header("zlib.h", decode_import("uncompress2", checksum, record, status, written, consumed))
    declaration["imports"][0]["wrapper"] = dict(module=module, name="decode_counts", parameters=["out", "input"])
    args = dict(revision=0, edits=[*edit.requests[1:], declaration])
    reply, imported = call(binary, graph, "apply", args)
    if reply["isError"]:
        raise ValueError(imported)
    binding, = imported["refactorings"][0]["declared_imports"]
    function = binding["wrapper"]
    snapshot = json.loads(graph.read_bytes())
    edit = GraphEdits(snapshot["revision"], snapshot["next_id"])
    observe = bind(library, "uncompress2")
    cases = list(fixtures())
    for case in cases:
        result, output_length, input_length, _ = observe(case)
        expected = dict(record=record, fields={str(status):result, str(written):dict(size=output_length),
                                              str(consumed):dict(size=input_length)})
        edit.node("requirement", targets=[function], retained=True, inputs=input_fixture(case),
                  expected_result=expected, statement="Preserve zlib status, lengths and output bytes")
    edit.commit(binary, graph)
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        reply, verified = call(binary, graph, "verify", dict(summary=True, strict=True))
    if reply["isError"] or verified["native_checks"] != len(cases):
        raise ValueError(verified)
    reply, view = call(binary, graph, "overview", dict(view="public_api", module=module))
    signature, = view["functions"]
    if reply["isError"] or signature["returns"] != dict(record=record):
        raise ValueError(view)
    return dict(version=version, imports=imported["refactorings"][0]["declared_imports"],
                native_checks=verified["native_checks"],
                signature={key: signature[key] for key in ("id", "name", "parameters", "returns")})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--automatic-inheritance", action="store_true")
    parser.add_argument("--public-counts", choices=("derive", "inherit"))
    parser.add_argument("--from-header",action="store_true")
    parser.add_argument("--approved-oracle",action="store_true")
    parser.add_argument("--import-wrapper", action="store_true", help="generate and verify a native record wrapper")
    args = parser.parse_args()
    binary = args.binary.resolve()
    repository = args.repository.resolve()
    cases = list(fixtures())
    with TemporaryDirectory(prefix="mizume-zlib-workflow-") as work:
        root = Path(work).resolve()
        if args.import_wrapper:
            print(json.dumps(imported_record_wrapper(binary, repository, root), indent=2, sort_keys=True))
            return
        project_dir = root / "project"
        project_dir.mkdir()
        assets = root / "archives"
        assets.mkdir()
        versions = []
        for (version, (commit, _)), symbol in zip(RELEASES.items(), ("uncompress", "uncompress2", "uncompress2_z"), strict=True):
            source = root / version
            library = build(repository, version, commit, source, "clang")
            function = bind(library, symbol)
            digest, library_path = archive(source, version, assets)
            materials = dict(version=version, symbol=symbol, source=source, digest=digest, archive=library_path,
                             observed=[function(case) for case in cases])
            if args.from_header:
                headers = project_dir / "headers" / version
                headers.mkdir(parents=True)
                for name in ("zlib.h","zconf.h"):
                    shutil.copyfile(source/name,headers/name)
                materials["header"] = (headers/"zlib.h").relative_to(project_dir).as_posix()
            versions.append(materials)
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
            releases, refusal, counted = mizume_versions(
                binary,project_dir,versions,cases,args.automatic_inheritance or args.approved_oracle,
                args.public_counts,args.from_header,args.approved_oracle,
            )
        controls = {}
        for arm in ("rust", "cpp"):
            observations = [
                native_control(arm, root / f"{arm}-{version['version']}", version, cases, index != 0)
                for index, version in enumerate(versions)
            ]
            if observations != [release["client"] for release in releases]:
                raise ValueError(f"{arm} did not match the same native tests")
            wrong = native_control(arm, root / f"{arm}-wrong", versions[-1], cases, True, wrong_field=True)
            if wrong[LEGACY]["failed"] != 0 or wrong[DETAIL]["failed"] == 0:
                raise ValueError("the independent client did not isolate the wrong projection")
            controls[arm] = {"client": observations, "wrong_field_client": wrong}
            if counted is not None:
                client = native_control(arm, root / f"{arm}-counted", versions[-1], cases, True,
                                        counted=("written", "consumed"))
                if client != counted["client"]:
                    raise ValueError(f"{arm} did not match the counted public ABI")
                controls[arm]["counted_client"] = client
                wrong = native_control(arm, root / f"{arm}-wrong-counts", versions[-1], cases, True,
                                       counted=("consumed", "written"))
                if wrong[LEGACY] != client[LEGACY] or wrong[DETAIL] != client[DETAIL] or not wrong[COUNTS]["failed"]:
                    raise ValueError("the independent client did not isolate the swapped length outputs")
                controls[arm]["wrong_count_mapping_client"] = wrong
        data = {"mizume_sha256": sha256(binary.read_bytes()).hexdigest(),
                "archives": {version["version"]:version["digest"] for version in versions},
                "cases": len(cases), "mizume_releases": releases, "wrong_field_rejected": refusal,
                "source_controls": controls}
        if counted is not None:
            data["counted_publication"] = counted
        if args.from_header:
            data["from_header"] = True
    print(json.dumps(data, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
