"""Carry a public ABI on actual upstream LZ4 binaries without a baseline adapter."""

import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from random import Random
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.compatibility.lz4_partial_contract import GUARD, encode, plaintexts
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name

SYMBOL = "LZ4_decompress_safe"
IMPLEMENTATION = "mizume_lz4_decompress"
RELEASES = (
    ("v1.9.4", "5ff839680134437dbf4678f3d0c7b371d84f4964", 10904),
    ("v1.10.0", "ebb370ca83af193212df4dcbadcc5d87bc0de2f0", 11000),
)
ARGUMENTS = [dict(kind="bytes", address=0, length=2), dict(kind="bytes", address=1, length=3)]
CPP = f"""
#include "approved.h"
extern "C" int {IMPLEMENTATION}(const char *, char *, int, int);
extern "C" int {SYMBOL}(const char *src, char *dst, int size, int capacity) {{
    if (size < 0 || capacity < 0) return -1;
    return {IMPLEMENTATION}(src, dst, size, capacity) ADJUST;
}}
"""
RUST = f"""
use std::ffi::{{c_char, c_int}};
unsafe extern "C" {{
    fn {IMPLEMENTATION}(src: *const c_char, dst: *mut c_char, size: c_int, capacity: c_int) -> c_int;
}}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {SYMBOL}(src: *const c_char, dst: *mut c_char, size: c_int, capacity: c_int) -> c_int {{
    if size < 0 || capacity < 0 {{ return -1; }}
    let value = unsafe {{ {IMPLEMENTATION}(src, dst, size, capacity) }};
    value ADJUST
}}
"""


def build_upstream(repository, release, work):
    tag, revision, version = release
    if git(repository, "rev-parse", "HEAD").stdout.strip() != revision:
        raise ValueError(f"{tag} must be checked out at {revision}")
    sources = work / tag
    sources.mkdir()
    for path in ("lz4.h", "lz4.c"):
        (sources / path).write_bytes(command(["git", "show", f"{revision}:lib/{path}"], repository))
    binary = work / library_name(tag)
    command(["clang", "-O2", *SHARED_COMPILER_OPTIONS, sources / "lz4.c", "-o", binary], work)
    api = ctypes.CDLL(str(binary))
    api.LZ4_versionNumber.restype = ctypes.c_int
    if api.LZ4_versionNumber() != version:
        raise ValueError("the loaded upstream library has a different version")
    api.LZ4_compressBound.argtypes = (ctypes.c_int,)
    api.LZ4_compressBound.restype = ctypes.c_int
    api.LZ4_compress_default.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int)
    api.LZ4_compress_default.restype = ctypes.c_int
    return binary, sources, api


def prepare_dependency(source, work):
    obj = work / "lz4.o"
    command(["clang", "-O2", "-fPIC", f"-D{SYMBOL}={IMPLEMENTATION}",
             "-c", source / "lz4.c", "-o", obj], work)
    archive = work / "upstream.a"
    command(["ar", "rcs", archive, obj], work)
    checksum = sha256(archive.read_bytes()).hexdigest()
    assets = work / "assets"
    assets.mkdir()
    archive.rename(assets / f"{checksum}.a")
    return assets, checksum


def cases(api, data):
    return [(encode(api, payload), payload) for payload in data]


def independent_data():
    rng = Random(5130)
    for size in (0, 3, 17, 31, 65, 253, 511, 1025, 5119, 8192):
        yield b"\x82" * size
        yield rng.randbytes(size)


def observe(library, fixtures, malformed_result=False, negative_guard=False):
    function = getattr(ctypes.CDLL(str(library)), SYMBOL)
    function.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int)
    function.restype = ctypes.c_int
    observed = 0
    short_checks = 0
    for block, plain in fixtures:
        capacity = len(plain)
        out = ctypes.create_string_buffer(b"\xa5" * capacity + GUARD)
        status = function(block, out, len(block), capacity)
        if status != capacity + int(malformed_result) or out.raw[:capacity] != plain:
            raise ValueError("unexpected result for the independent C caller", library, capacity, status)
        if out.raw[capacity:capacity + len(GUARD)] != GUARD:
            raise ValueError("bytes after the passed destination length changed")
        observed += 1
        if capacity > 0 and not malformed_result:
            shorter = capacity - 1
            out = ctypes.create_string_buffer(b"\xa5" * shorter + GUARD)
            if function(block, out, len(block), shorter) >= 0:
                raise ValueError("the independent C caller accepted insufficient capacity")
            if out.raw[shorter:shorter + len(GUARD)] != GUARD:
                raise ValueError("bytes after the short destination length changed")
            short_checks += 1
    if negative_guard:
        for source, capacity in ((-1, 0), (0, -(2**31)), (-1, -1)):
            if function(None, None, source, capacity) != -1:
                raise ValueError("the explicitly approved negative-length result changed")
    return dict(exact_output=observed, insufficient_capacity=short_checks,
                negative_length_policy=3 if negative_guard else 0)


def build_control(arm, directory, archive, bad=False):
    suffix, source = ("rs", RUST) if arm == "rust" else ("cpp", CPP)
    tag = f"{arm}-bad" if bad else arm
    path = directory / f"{tag}.{suffix}"
    path.write_text(source.replace("ADJUST", "+ 1" if bad else ""))
    image = directory / library_name(tag)
    if arm == "rust":
        args = ["rustc", "--edition=2024", "--crate-type", "cdylib", "-O", path,
                "-C", f"link-arg={archive}", "-o", image]
    else:
        args = ["clang++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", *SHARED_COMPILER_OPTIONS,
                path, archive, "-o", image]
    command(args, directory)
    return image


def request(binary, graph, tool, args, success=True):
    payload = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
    process = subprocess.run([binary, "call", graph, tool, payload], cwd=graph.parent,
                             capture_output=True, timeout=90)
    if process.returncode != (0 if success else 1):
        raise ValueError(tool, process.stdout.decode(), process.stderr.decode())
    return json.loads(process.stdout), len(payload.encode())


def contract(binary, directory, old, fixtures):
    graph = directory / "public.spg.json"
    declaration = {"op":"declare_c_contracts","header":"approved.h","module":"decoder",
                   "contracts":[{"symbol":SYMBOL,"arguments":ARGUMENTS,"on_negative_length":-1}]}
    result, request_bytes = request(binary, graph, "apply", dict(revision=0, edits=[declaration]))
    declared, = result["refactorings"][0]["declared_contracts"]
    next_id = json.loads(graph.read_bytes())["next_id"]
    e = GraphEdits(result["revision"], next_id)
    for block, plain in fixtures:
        e.node("requirement", statement="Keep decoded bytes and exact returned size",
               retained=True, targets=[declared["export"]], expected_result=len(plain),
               inputs=[list(block), {"output":{"initial":[165] * len(plain),"expected":list(plain)}}])
    e.commit(binary, graph)
    started = monotonic()
    result = json.loads(command([binary, "check-library", graph, old, directory / "approved.h"], directory))
    audit_seconds = monotonic() - started
    manifest = result["baseline_evidence"]
    if result["checked_examples"] != len(fixtures) or manifest["library"]["sha256"] != sha256(old.read_bytes()).hexdigest():
        raise ValueError("the native record does not attest every carried example and the exact artifact", result)
    evidence = directory / "approved.json"
    evidence.write_text(json.dumps(manifest, separators=(",", ":")) + "\n")
    git(directory, "init", "--quiet")
    git(directory, "add", graph.name, evidence.name, "approved.h")
    git(directory, "commit", "--quiet", "-m", "Approve the existing public LZ4 declaration and observed behavior")
    base = git(directory, "rev-parse", "HEAD").stdout.strip()
    return graph, declared, base, evidence.name, dict(
        apply_request_bytes=request_bytes, checks=len(fixtures),
        old_audit_seconds=round(audit_seconds, 6))


def release_edits(graph, declared, archive, defective=False):
    snapshot = json.loads(graph.read_bytes())
    e = GraphEdits(snapshot["revision"], snapshot["next_id"])
    imported = e.next_id
    e.next_id += 1
    e.requests.append(dict(op="import_c_header", header="implementation.h", imports=[
        dict(symbol=IMPLEMENTATION, arguments=ARGUMENTS, archive=archive, on_overflow=-1,
             non_null_empty=[0, 1])
    ]))
    args = [e.read(parameter) for parameter in declared["parameters"]]
    result = {"kind":"unsafe_c_call", "import":imported, "args":args}
    if defective:
        call = e.node(**result)
        result = dict(kind="binary", op="add", left=call, right=e.integer(1))
    e.requests.append(dict(op="replace", id=declared["result_hole"], node=result))
    return e.requests[1:]


def run(binary, work, repos):
    old, new = tuple(build_upstream(repo, release, work) for repo, release in zip(repos, RELEASES))
    (work / "approved.h").write_bytes((old[1] / "lz4.h").read_bytes())
    (work / "implementation.h").write_text(
        f"int {IMPLEMENTATION}(const char *src, char *dst, int compressedSize, int dstCapacity);\n")
    reference = cases(old[2], (data for _, data in plaintexts() if data))
    held_out = [case for api in (old[2], new[2]) for case in cases(api, independent_data())]
    outcomes = {
        release[0]: observe(image, held_out)
        for release, (image, _, _) in zip(RELEASES, (old, new))
    }
    upstream_digests = {rel[0]: dict(
        commit=rel[1], header_sha256=sha256((source / "lz4.h").read_bytes()).hexdigest(),
        source_sha256=sha256((source / "lz4.c").read_bytes()).hexdigest(),
        library_sha256=sha256(image.read_bytes()).hexdigest(),
    ) for rel, (image, source, _) in zip(RELEASES, (old, new))}
    graph, declared, approved, evidence, approval = contract(binary, work, old[0], reference)
    new_check = json.loads(command([binary, "check-library", graph, new[0], new[1] / "lz4.h"], work))
    if new_check["checked_examples"] != len(reference):
        raise ValueError("the unmodified new upstream binary must preserve the original examples")
    assets, digest = prepare_dependency(new[1], work)
    (work / "old-unavailable").mkdir()
    old[0].rename(work / "old-unavailable" / old[0].name)
    start = graph.read_bytes()
    native = library_name("migrated")
    publication = dict(revision=json.loads(start)["revision"], artifact="dylib", output=native,
                       preserve_from=approved, baseline_evidence=evidence)
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        rejected, _ = request(binary, graph, "deliver", dict(
            publication, edits=release_edits(graph, declared, digest, defective=True)), success=False)
        if (not rejected.get("diagnostics") or (work / native).exists() or graph.read_bytes() != start):
            raise ValueError("the changed result must roll back publication and the graph")
        edits = release_edits(graph, declared, digest)
        delivered, request_bytes = request(binary, graph, "deliver", dict(publication, edits=edits))
    if (delivered["artifact"]["status"] != "published"
        or delivered["preservation"]["baseline_evidence"]["used"] != len(reference)
        or len(delivered["verified_requirements"]) != len(reference)):
        raise ValueError("the first Mizume release must recheck every approved C observation", delivered)
    comparisons = {"mizume": observe(work / native, held_out, negative_guard=True)}
    rejected_controls = {}
    for arm in ("rust", "cpp"):
        archive = assets / f"{digest}.a"
        image = build_control(arm, work, archive)
        comparisons[arm] = observe(image, held_out, negative_guard=True)
        defective = build_control(arm, work, archive, bad=True)
        observe(defective, held_out, malformed_result=True, negative_guard=True)
        checked = subprocess.run(
            [binary, "check-library", graph, defective, work / "approved.h"],
            cwd=work, capture_output=True, timeout=90)
        report = json.loads(checked.stdout)
        failures = report.get("diagnostics", [])
        summary = failures[0].get("native_failure_summary", {}) if failures else {}
        count = summary.get("total_examples", len(failures))
        if (checked.returncode != 1 or count != len(reference) or "baseline_evidence" in report
                or any(row["code"] != "function_example_failed" for row in failures)):
            raise ValueError("the same oracle must also reject an equivalent source-language change", report)
        rejected_controls[arm] = count
    return dict(
        host=platform.platform(), processor_sha256=sha256(binary.read_bytes()).hexdigest(),
        upstream=upstream_digests, migration_dependency_sha256=digest,
        upstream_independent=outcomes, stored_cases=len(reference),
        direct_audit_new_upstream=new_check["checked_examples"],
        approval=approval,
        migrated=dict(edits=len(edits), request_bytes=request_bytes,
                      old_observations_used=delivered["preservation"]["baseline_evidence"]["used"],
                      rejected=sorted({d["code"] for d in rejected["diagnostics"]})),
        migrated_independent=comparisons, source_control_rejections=rejected_controls,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("v1_9_4", type=Path)
    parser.add_argument("v1_10_0", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-lz4-public-") as directory:
        work = Path(directory).resolve()
        result = run(args.binary.resolve(), work, [args.v1_9_4.resolve(), args.v1_10_0.resolve()])
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
