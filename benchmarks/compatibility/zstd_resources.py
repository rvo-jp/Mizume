"""Publish a scoped Zstandard decoder over two pinned C releases."""

from argparse import ArgumentParser
from hashlib import sha256
import ctypes
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint, publish


RELEASES = {
    "v1.5.5": "63779c798237346c2b245c546c40b72a5a5913fe",
    "v1.5.7": "f8745da6ff1ad1e7bab384bd1f9d742439278e99",
}
GUARD = b"Mizume!"
FILL = b"\xa5"
PARAMETERS = (("out_first", "byte_output"), ("first", "byte_view"),
              ("out_second", "byte_output"), ("second", "byte_view"))
C_PARAMETERS = ["mutable_bytes", "const_bytes"] * 2
CPP_CONTROL = """
#include "zstd.h"
#include <cstdint>
#include <memory>

extern "C" int32_t decode_pair(void *out_first, size_t cap_first, const void *first, size_t len_first,
                               void *out_second, size_t cap_second, const void *second, size_t len_second) {
    std::unique_ptr<ZSTD_DCtx, decltype(&ZSTD_freeDCtx)> handle(ZSTD_createDCtx(), ZSTD_freeDCtx);
    if (!handle) return 4;
    uint8_t empty = 0;
    if (!out_first && cap_first == 0) out_first = &empty;
    if (!out_second && cap_second == 0) out_second = &empty;
    auto a = ZSTD_decompressDCtx(handle.get(), out_first, cap_first, first, len_first);
    auto b = ZSTD_decompressDCtx(handle.get(), out_second, cap_second, second, len_second);
    return static_cast<int32_t>(ZSTD_isError(a) + 2 * ZSTD_isError(b));
}
"""
RUST_CONTROL = """
use std::{ffi::c_void, ptr::NonNull};

#[repr(C)]
struct RawContext { _opaque: [u8; 0] }

unsafe extern "C" {
    fn ZSTD_createDCtx() -> *mut RawContext;
    fn ZSTD_freeDCtx(context: *mut RawContext) -> usize;
    fn ZSTD_decompressDCtx(context: *mut RawContext, out: *mut c_void, capacity: usize,
                          input: *const c_void, length: usize) -> usize;
    fn ZSTD_isError(status: usize) -> u32;
}

struct Context(NonNull<RawContext>);
impl Drop for Context {
    fn drop(&mut self) { unsafe { ZSTD_freeDCtx(self.0.as_ptr()); } }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn decode_pair(mut out_first: *mut c_void, cap_first: usize,
                                     first: *const c_void, len_first: usize, mut out_second: *mut c_void,
                                     cap_second: usize, second: *const c_void, len_second: usize) -> i32 {
    let Some(handle) = NonNull::new(unsafe { ZSTD_createDCtx() }).map(Context) else { return 4; };
    let mut empty = 0u8;
    if out_first.is_null() && cap_first == 0 { out_first = (&mut empty as *mut u8).cast(); }
    if out_second.is_null() && cap_second == 0 { out_second = (&mut empty as *mut u8).cast(); }
    let a = unsafe { ZSTD_decompressDCtx(handle.0.as_ptr(), out_first, cap_first, first, len_first) };
    let b = unsafe { ZSTD_decompressDCtx(handle.0.as_ptr(), out_second, cap_second, second, len_second) };
    unsafe { (ZSTD_isError(a) + 2 * ZSTD_isError(b)) as i32 }
}
"""


def build(repository, version, commit, source, assets):
    resolved = command(["git", "rev-parse", f"{version}^{{commit}}"], repository).decode().strip()
    if resolved != commit:
        raise ValueError(f"{version} must resolve to {commit}")
    source.mkdir()
    tar = command(["git", "archive", commit], repository)
    command(["tar", "-x", "-f", "-"], source, stdin=tar)
    flags = ["CFLAGS=-O3 -fPIC"] if LINUX else []
    command(["make", "-j2", "-C", "lib", *flags, "libzstd.a"], source)
    built = source / "lib/libzstd.a"
    archive = assets / f"{version}.a"
    if LINUX:
        shutil.copyfile(built, archive)
    else:
        command(["libtool", "-static", "-D", "-o", archive, built], source)
    digest = sha256(archive.read_bytes()).hexdigest()
    pinned = assets / f"{digest}.a"
    archive.rename(pinned)
    image = source / library_name("reference")
    force_archive = (["-Wl,--whole-archive", pinned, "-Wl,--no-whole-archive"] if LINUX
                     else ["-Xlinker", "-force_load", "-Xlinker", pinned])
    command(["clang", *SHARED_COMPILER_OPTIONS, *force_archive, "-o", image], source)
    reference = ctypes.CDLL(str(image))
    reference.ZSTD_versionString.restype = ctypes.c_char_p
    if reference.ZSTD_versionString() != version[1:].encode():
        raise ValueError("the independent result must come from the selected release")
    return source, digest, pinned, reference


def fixtures(reference):
    size = ctypes.c_size_t
    pointer = ctypes.c_void_p
    reference.ZSTD_compressBound.argtypes = (size,)
    reference.ZSTD_compressBound.restype = size
    reference.ZSTD_compress.argtypes = (pointer, size, pointer, size, ctypes.c_int)
    reference.ZSTD_compress.restype = size
    reference.ZSTD_isError.argtypes = (size,)
    reference.ZSTD_isError.restype = ctypes.c_uint

    def encode(plain, level):
        capacity = reference.ZSTD_compressBound(len(plain))
        output = ctypes.create_string_buffer(capacity)
        written = reference.ZSTD_compress(output, capacity, plain, len(plain), level)
        if reference.ZSTD_isError(written) or written > capacity:
            raise ValueError("could not build a valid independent frame")
        return output.raw[:written]

    seen = set()
    for first, second in ((b"", b"sample" * 4), (bytes(range(64)), b"ab" * 200), (b"Mizume" * 25, bytes(range(255)))):
        for level in (1, 3, 6):
            frames = [encode(plain, level) for plain in (first, second)]
            for a, b in ((0, 0), (3, 4), (0, -1), (-1, 0), (-1, -1)):
                capacities = (max(0, len(first)+a), max(0, len(second)+b))
                key = (*frames, *capacities)
                if key not in seen:
                    seen.add(key)
                    yield list(zip(frames, (first,second), capacities, strict=True))


def storage(fixture):
    _, _, capacity = fixture
    data = GUARD + FILL * capacity + GUARD
    target = ctypes.create_string_buffer(data, len(data))
    return target, ctypes.byref(target, len(GUARD))


def check_output(fixture, target, failed):
    _, plain, capacity = fixture
    actual = target.raw
    if actual[:len(GUARD)] != GUARD or actual[-len(GUARD):] != GUARD:
        raise ValueError("a decoder touched a guard outside the supplied view")
    if not failed:
        expected = plain + FILL * (capacity - len(plain))
        if actual[len(GUARD):-len(GUARD)] != expected:
            raise ValueError("a decoder did not preserve the frame or untouched output")


def observe_reference(reference, cases):
    reference.ZSTD_decompress.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
    reference.ZSTD_decompress.restype = ctypes.c_size_t
    reference.ZSTD_isError.argtypes = (ctypes.c_size_t,)
    reference.ZSTD_isError.restype = ctypes.c_uint
    statuses = []
    for pair in cases:
        bits = 0
        for index, (frame, plain, capacity) in enumerate(pair):
            target, output = storage(pair[index])
            value = reference.ZSTD_decompress(output, capacity, frame, len(frame))
            failed = bool(reference.ZSTD_isError(value))
            if failed != (capacity < len(plain)) or (not failed and value != len(plain)):
                raise ValueError("upstream behavior disagreed with the independently prepared frames")
            check_output(pair[index], target, failed)
            bits |= int(failed) << index
        statuses.append(bits)
    return statuses


def grade_image(image, cases, expected):
    native = ctypes.CDLL(str(image)).decode_pair
    native.argtypes = (ctypes.c_void_p, ctypes.c_size_t) * 4
    native.restype = ctypes.c_int32
    for pair, status in zip(cases, expected, strict=True):
        targets = [storage(fixture) for fixture in pair]
        inputs = []
        for (frame, _, capacity), (_, output) in zip(pair, targets, strict=True):
            inputs.extend((output, capacity, frame, len(frame)))
        if native(*inputs) != status:
            raise ValueError("the public adapter did not report the same per-frame outcomes")
        for index, (fixture, (target, _)) in enumerate(zip(pair, targets, strict=True)):
            check_output(fixture, target, status & (1 << index))
    return len(cases)


def grade_controls(source, archive, cases, expected):
    controls = {}
    for name, text in (("cpp",CPP_CONTROL),("rust",RUST_CONTROL)):
        path = source / ("compare.cpp" if name == "cpp" else "compare.rs")
        path.write_text(text)
        image = source / library_name(f"compare-{name}")
        if name == "cpp":
            command(["clang++","-std=c++17","-O2",*SHARED_COMPILER_OPTIONS,"-I",source/"lib",
                     path,archive,"-o",image],source)
        else:
            command(["rustc","--edition=2024","--crate-type","cdylib","-O",path,
                     "-C",f"link-arg={archive}","-o",image],source)
        controls[name] = grade_image(image,cases,expected)
    return controls


def graph_fixture(pair, expected):
    inputs = []
    for index, (frame, plain, capacity) in enumerate(pair):
        output = {"initial":list(FILL * capacity)}
        if not expected & (1 << index):
            output["expected"] = list(plain + FILL * (capacity - len(plain)))
        inputs.extend(({"output":output}, list(frame)))
    return inputs


def setup_graph(binary, graph, digest, cases, observed, shared_archive, from_header):
    e = GraphEdits()
    dependency = None
    pin = digest
    if shared_archive:
        dependency = e.node("native_archive",name="Zstandard",sha256=digest)
        pin = {"dependency":dependency}
    resource = dict(kind="c_resource",c_tag="ZSTD_DCtx_s", acquire="ZSTD_createDCtx",
                    release="ZSTD_freeDCtx", release_returns="size", archive=pin)
    owner = e.node(**resource)
    decoder = e.node("c_import", symbol="ZSTD_decompressDCtx", non_null_empty=[0],
                     signature={"params":C_PARAMETERS[:2],"returns":"size"},
                     borrow={"resource":owner,"argument":0})
    oracle = dict(kind="c_import",symbol="ZSTD_isError",signature={"params":["size"],"returns":"u32"},
                  archive=pin)
    error = e.node(**oracle)
    binding_sizes = None
    if from_header:
        manual = e.requests[-2:]
        planned = dict(op="import_c_header",header="upstream.h",imports=[
            {"symbol":"ZSTD_decompressDCtx","non_null_empty":[0],"arguments":[
                {"kind":"resource","parameter":0,"resource":owner},
                {"kind":"bytes","address":1,"length":2},{"kind":"bytes","address":3,"length":4},
            ]},
            {"symbol":"ZSTD_isError","archive":pin,"arguments":[{"kind":"value","parameter":0}]},
        ])
        e.requests[-2:] = [planned]
        binding_sizes = {name:sum(len(json.dumps(edit,separators=(",",":")).encode()) for edit in edits)
                         for name,edits in (("manual",manual),("from_header",[planned]))}
    params = [e.node("parameter",name=name,ty=ty) for name,ty in PARAMETERS]
    result = e.node("let",name="status",ty="i32",value=e.integer(4))
    scope = e.next_id
    e.node("with_c_resource",resource=owner,body=scope+1,on_unavailable=scope+2)
    body = e.node("block",statements=[])
    e.node("block",statements=[])

    def status(args):
        decode = e.node("unsafe_c_call", **{"import":decoder,"args":[e.read(param) for param in args],
                                            "scope":scope})
        return e.node("unsafe_c_call", **{"import":error,"args":[decode]})

    bits = e.binary("add",status(params[:2]),e.binary("multiply",status(params[2:]),e.integer(2)))
    assignment = e.node("set",binding=result,value=bits)
    e.requests.append(dict(op="replace",id=body,node=dict(kind="block",statements=[assignment])))
    function = e.node("function",name="decode_pair",params=params,returns="i32",result=e.read(result),
                      body=e.node("block",statements=[result,scope]))
    export = e.node("c_export",symbol="decode_pair",function=function,
                    signature={"params":C_PARAMETERS,"returns":"i32"})
    e.node("module",name="decoder",functions=[function],exports=[function])
    for pair, expected in zip(cases, observed, strict=True):
        e.node("requirement",statement="Preserve independent frame outcomes and successful output bytes",
               targets=[function],inputs=graph_fixture(pair,expected),expected_result=expected,retained=True)
    e.commit(binary, graph)
    if from_header:
        registry = json.loads(graph.read_bytes())["nodes"]
        oracle = registry[str(error)]
        if (registry[str(decoder)]["signature"] != {"params":C_PARAMETERS[:2],"returns":"size"}
                or oracle["signature"] != {"params":["size"],"returns":"u32"}):
            raise ValueError("the generated C binding must match the native signature")
    return owner, resource, error, oracle, export, dependency, binding_sizes


def check_header(binary, graph, source, name):
    reply, result = call(binary, graph, "build", dict(artifact="c_import_header", output=name))
    if reply["isError"]:
        raise ValueError(result)
    for compiler, standard, language in (("clang","c17","c"),("clang++","c++17","c++")):
        command([compiler,f"-std={standard}","-fsyntax-only","-x",language,
                 "-include",source/"lib/zstd.h","-include",graph.parent/name,os.devnull], graph.parent)


def publish_approved_update(binary, graph, revision, edit, old_digest, output, reference, headers):
    project = graph.parent
    git(project, "add", "--", *headers)
    git(project, "commit", "--quiet", "-m", "Approve both upstream headers")
    approval = git(project, "rev-parse", "HEAD").stdout.strip()
    policy = project.parent / "release.json"
    archive = edit["id"]
    policy.write_text(json.dumps(dict(
        format=1, artifact="dylib", preserve_from=reference, native_headers=[dict(
            archive=archive, sha256=edit["node"]["sha256"], commit=approval, header=headers[0], files=headers,
        )],
    )))
    (project / headers[1]).unlink()
    reply, staged = call(binary, graph, "apply", dict(revision=revision, edits=[edit]))
    if reply["isError"]:
        raise ValueError(staged)
    revision = staged["revision"]
    submitted = graph.read_bytes()
    downgrade = library_name("unexpected-old-archive")
    earlier = dict(edit, node=dict(edit["node"], sha256=old_digest))
    previous = dict(revision=revision, output=downgrade, edits=[earlier])
    with patch.dict(os.environ):
        os.environ.pop("MIZUME_RELEASE_POLICY", None)
        reply, permitted = call(binary, graph, "deliver", dict(
            previous, preserve_from=reference, artifact="dylib", dry_run=True,
        ))
    if (reply["isError"] or permitted["artifact"]["status"] != "verified"
            or graph.read_bytes() != submitted or (project / downgrade).exists()):
        raise ValueError("the old version should satisfy the saved functional cases", permitted)
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        reply, rejected = call(binary, graph, "deliver", previous)
        [issue] = rejected["diagnostics"]
        if (not reply["isError"] or issue["code"] != "unapproved_native_archive"
                or (project / downgrade).exists() or graph.read_bytes() != submitted):
            raise ValueError("the host must refuse the unapproved dependency", rejected)
        result, wire = publish(binary, graph, revision, [], output, reference)
    if graph.read_bytes() != submitted or result["native_headers"] != [dict(archive=archive, checked_import_symbols=4)]:
        raise ValueError("publication must check the approved headers without editing the candidate", result)
    previous_examples = len(permitted["verified_requirements"])
    if previous_examples != len(result["verified_requirements"]) or permitted["preservation"]["checks"]["status"] != "passed":
        raise ValueError("the previous archive should pass the same functional release checks", permitted)
    return result, wire, dict(checked_import_symbols=4, submission_edits=1, unapproved_archive=issue["code"],
                              previous_archive_verified_examples=previous_examples)


def run(binary, repository, root, shared_archive, from_header, check_update_header=False, host_header_policy=False):
    assets = root / "archives"
    assets.mkdir()
    builds = [build(repository,version,commit,root/version,assets) for version,commit in RELEASES.items()]
    cases = list(fixtures(builds[0][3]))
    observed = [observe_reference(reference,cases) for _,_,_,reference in builds]
    if observed[0] != observed[1]:
        raise ValueError("the releases disagreed on the representative corpus")
    project = root / "project"
    project.mkdir()
    if from_header:
        shutil.copyfile(builds[0][0]/"lib/zstd.h",project/"upstream.h")
    graph = project / "decoder.spg.json"
    receipts = []
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
        owner, resource, error, oracle, boundary, dependency, binding = setup_graph(
            binary,graph,builds[0][1],cases,observed[0],shared_archive,from_header,
        )
        git(project,"init","--quiet")
        reference = None
        revision = 1
        for index, (source,digest,archive,_) in enumerate(builds):
            headers = None
            if reference is None:
                edits = [dict(op="inherit_c_examples",id=boundary)]
            elif check_update_header or host_header_policy:
                headers = ["update.h", "zstd_errors.h"]
                shutil.copyfile(source / "lib/zstd.h", project / headers[0])
                shutil.copyfile(source / "lib/zstd_errors.h", project / headers[1])
                edits = [dict(op="update_native_archive", id=dependency, header=headers[0], sha256=digest)]
                if host_header_policy:
                    edits = [dict(op="replace", id=dependency,
                                  node=dict(kind="native_archive", name="Zstandard", sha256=digest))]
            elif dependency is not None:
                edits = [dict(op="replace",id=dependency,node=dict(kind="native_archive",name="Zstandard",sha256=digest))]
            else:
                edits = [dict(op="replace",id=owner,node=dict(resource,archive=digest)),
                         dict(op="replace",id=error,node=dict(oracle,archive=digest))]
            name = library_name(f"decoder-{index}")
            details = {}
            if host_header_policy and headers:
                result, wire, details = publish_approved_update(binary, graph, revision, edits[0], builds[0][1],
                                                                name, reference, headers)
                edits = []
            else:
                result, wire = publish(binary,graph,revision,edits,name,reference)
            if len(result["verified_requirements"]) != 2 * len(cases):
                raise ValueError("each fixture must pass through the direct and C entry points")
            if reference and result["preservation"]["checks"]["old_examples"]["passed"] != 2 * len(cases):
                raise ValueError("the upgrade must preserve all approved observations")
            passed = grade_image(project/name,cases,observed[index])
            controls = grade_controls(source,archive,cases,observed[index])
            check_header(binary,graph,source,f"imports-{index}.h")
            receipt = dict(version=source.name, archive_sha256=digest, public_cases=passed,
                           publication_edits=len(edits), publication_request_bytes=wire,
                           verified_examples=len(result["verified_requirements"]), sources=controls, **details)
            if edits and edits[0]["op"] == "update_native_archive":
                check, = result["refactorings"]
                if check != dict(edit=0, native_archive=dependency, checked_import_symbols=4):
                    raise ValueError("confirm acquisition, release, borrowing, and the independent import", check)
                receipt["checked_import_symbols"] = check["checked_import_symbols"]
            receipts.append(receipt)
            revision = result["revision"]
            reference = checkpoint(graph, f"Approve {source.name} and the resource lifetime")
    result = {"mizume_sha256":sha256(binary.read_bytes()).hexdigest(),"cases":len(cases),
              "platform":command(["uname","-sm"],root).decode().strip(),
              "status_counts":{kind:observed[0].count(kind) for kind in sorted(set(observed[0]))},
              "publications":receipts}
    if binding:
        result["binding_edit_bytes"] = binding
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--shared-archive",action="store_true")
    parser.add_argument("--from-header",action="store_true")
    header_mode = parser.add_mutually_exclusive_group()
    header_mode.add_argument("--check-update-header", action="store_true")
    header_mode.add_argument("--host-header-policy", action="store_true")
    args = parser.parse_args()
    if (args.check_update_header or args.host_header_policy) and not args.shared_archive:
        parser.error("header checks require --shared-archive")
    with TemporaryDirectory(prefix="mizume-zstd-resources-") as work:
        result = run(args.binary.resolve(),args.repository.resolve(),Path(work).resolve(),
                     args.shared_archive,args.from_header,args.check_update_header,args.host_header_policy)
    print(json.dumps(result,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
