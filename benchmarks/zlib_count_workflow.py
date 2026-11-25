"""Publish and evolve a Coctra API backed by three released zlib versions."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from api_migration import GraphEdits, ROOT
from concurrent_git import git
from draft_recovery import exchange
from literal_repair_replay import call
from native_example_batch_trials import semantic_snapshot
from zlib_count_contract import FILL, GUARD, RELEASES, bind, build, command, fixtures


LEGACY = "decode_stream"
DETAIL = "decode_consumed"
C_PARAMS = ["mutable_u8_bytes", "const_u8_bytes"]
GRAPH_PARAMS = [("out", "byte_output"), ("input", "byte_view")]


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


def cpp_control(symbol, details, field):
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
    return text


def rust_control(symbol, details, field):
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
    return text


def native_control(arm, directory, release, cases, details, wrong_field=False):
    directory.mkdir()
    image = directory / "decoder.dylib"
    symbol = release["symbol"]
    field = "written" if wrong_field else "consumed"
    if arm == "cpp":
        path = directory / "decoder.cpp"
        path.write_text(cpp_control(symbol, details, field))
        command(["clang++", "-std=c++17", "-O2", "-dynamiclib", "-I", release["source"],
                 path, release["archive"], "-o", image], directory)
    else:
        path = directory / "decoder.rs"
        path.write_text(rust_control(symbol, details, field))
        command(["rustc", "--edition=2024", "--crate-type", "cdylib", "-O", path,
                 "-C", f"link-arg={release['archive']}", "-o", image], directory)
    return grade(image, cases, release["observed"], details, wrong_field)


def coctra_versions(binary, directory, versions, cases, automatic_inheritance):
    first, second, third = versions
    graph = directory / "decode.spg.json"
    e = GraphEdits()
    status = e.node("record_field", name="status", ty="i32")
    written = e.node("record_field", name="written", ty="size")
    record = e.node("record_type", name="DecodeResult", fields=[status, written])
    imported = e.node(**decode_import("uncompress", first["digest"], record, status, written))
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

    snapshot = semantic_snapshot(graph)
    e = GraphEdits(snapshot["revision"], snapshot["next_id"])
    consumed = e.node("record_field", name="consumed", ty="size")
    e.requests.extend([
        dict(op="replace", id=record, node=dict(snapshot["nodes"][str(record)], fields=[status, written, consumed])),
        dict(op="replace", id=imported, node=decode_import(second["symbol"], second["digest"], record,
                                                         status, written, consumed)),
    ])
    detail, detail_c, result_id, inner_call, policy = project(e, decode, consumed, DETAIL, "size")
    e.requests.append(dict(op="replace", id=module, node=dict(snapshot["nodes"][str(module)],
                           functions=[decode, legacy, detail], exports=[decode, legacy, detail])))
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
    release, wire = publish(binary, graph, e.requests[0]["revision"], edits, "counts.dylib", approval)
    preservation = release["preservation"]["checks"]
    if (len(release["verified_requirements"]) != 3 * len(cases)
            or preservation["c_abi"]["preserved"] != 1 or preservation["old_examples"]["passed"] != len(cases)):
        raise ValueError("the additional field should preserve the legacy checks and C symbol")
    results.append({
        "zlib": second["symbol"], "native_examples": len(release["verified_requirements"]),
        "derived_examples": len(cases) * (1 if automatic_inheritance else 2),
        "publication_edits": len(edits), "publication_request_bytes": wire,
        "old_examples_rechecked": release["preservation"]["checks"]["old_examples"]["passed"],
        "client": grade(directory / "counts.dylib", cases, second["observed"], True),
        "header_sha256": check_header(binary, graph, second["source"], "counts-imports.h"),
    })
    if automatic_inheritance:
        inherited, = release["refactorings"]
        if inherited["inherited_examples"] != len(cases) or inherited["requirement"] != policy:
            raise ValueError("the kernel should inherit every distinct record observation")
        results[-1]["inherited_examples"] = inherited["inherited_examples"]
    approval = checkpoint(graph, "Approve both outputs of the verified stream decoder")
    edit = dict(op="replace", id=imported, node=decode_import(third["symbol"], third["digest"], record,
                                                            status, written, consumed))
    release, wire = publish(binary, graph, release["revision"], [edit], "size.dylib", approval)
    preservation = release["preservation"]["checks"]
    if (len(release["verified_requirements"]) != 3 * len(cases)
            or preservation["c_abi"]["preserved"] != 2
            or preservation["old_examples"]["passed"] != 3 * len(cases)):
        raise ValueError("the final dependency update should preserve both APIs and all retained examples")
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
    return results, first_diagnostic["code"]


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    parser.add_argument("--automatic-inheritance", action="store_true")
    args = parser.parse_args()
    binary = args.binary.resolve()
    repository = args.repository.resolve()
    cases = list(fixtures())
    with TemporaryDirectory(prefix="coctra-zlib-workflow-") as work:
        root = Path(work).resolve()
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
            versions.append(dict(version=version, symbol=symbol, source=source, digest=digest, archive=library_path,
                                 observed=[function(case) for case in cases]))
        with patch.dict(os.environ, {"COCTRA_NATIVE_ARCHIVES": str(assets)}):
            releases, refusal = coctra_versions(binary, project_dir, versions, cases, args.automatic_inheritance)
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
        data = {"coctra_sha256": sha256(binary.read_bytes()).hexdigest(),
                "archives": {version["version"]:version["digest"] for version in versions},
                "cases": len(cases), "coctra_releases": releases, "wrong_field_rejected": refusal,
                "source_controls": controls}
    print(json.dumps(data, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
