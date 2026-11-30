"""Build and run the same structural fixture on supported native targets."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from os import environ
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
from tempfile import TemporaryDirectory

from benchmarks.support import GraphEdits, ROOT, capture_process
from benchmarks.native.native_format import DYNAMIC_RPATH, library_name

HEADER = """#include <stddef.h>
#include <stdint.h>
uint32_t fingerprint(uint32_t seed, const uint8_t *buffer, size_t length);
size_t advance(size_t offset);
"""

CLIENT = """#include "generated.h"
#include <stdint.h>

int main(void) {
    const uint8_t buffer[] = {0x81, 0x20, 0x50};
    const uint32_t seed = UINT32_C(0xfedcba98);
    if (fingerprint(seed, buffer, sizeof buffer) != (seed ^ 0x81u)) return 1;
    if (fingerprint(seed, NULL, 0) != (seed ^ UINT32_MAX)) return 2;
    if (advance(UINT64_C(4294967299)) != UINT64_C(4294967304)) return 3;
    if (advance(SIZE_MAX - 1) != 3) return 4;
    return 0;
}
"""


def execute(binary, *args, cwd, data=None, expected=0, env=None):
    command = [binary, *args]
    timeout = 60
    code, stdout, stderr, _ = capture_process(command, cwd, timeout, data=data, env=env)
    if code is None:
        raise subprocess.TimeoutExpired(command, timeout, output=stdout, stderr=stderr)
    if code != expected:
        raise ValueError((binary, args, code, stdout, stderr))
    return stdout


def request(binary, graph, tool, args, *, env=None):
    return json.loads(execute(binary, "call", graph.name, tool, "-",
                              cwd=graph.parent, data=json.dumps(args).encode(), env=env))


def artifact_architecture(path, expected=None):
    if sys.platform == "linux":
        header = execute("readelf", "-h", path.name, cwd=path.parent).decode()
        properties = dict(line.strip().split(":", 1) for line in header.splitlines() if ":" in line)
        architectures = {"AArch64":"aarch64", "Advanced Micro Devices X86-64":"x86_64"}
        found = architectures.get(properties["Machine"].strip()) if properties["Class"].strip() == "ELF64" else None
    else:
        found = execute("lipo", "-archs", path.name, cwd=path.parent).decode().strip()
    if found is None or (expected is not None and found != expected):
        raise ValueError((path, found, expected))
    return found


def seed_graph(binary, graph):
    root = graph.parent
    (root / "original.h").write_text(HEADER)
    edits = GraphEdits()
    seed, = edits.parameters(["seed"])
    data = edits.node("parameter", name="buffer", ty="byte_view")
    first = edits.node("view_byte", view=edits.read(data), index=edits.node("size", value=0))
    fingerprint = edits.function("fingerprint", [seed,data], edits.binary("bit_xor", edits.read(seed), first))
    offset = edits.node("parameter", name="offset", ty="size")
    advanced = edits.binary("size_add", edits.read(offset), edits.node("size", value=5))
    advance = edits.node("function", name="advance", params=[offset], returns="size", result=advanced,
                         body=edits.node("block", statements=[]))
    entry = edits.function("entry", [], edits.integer(42))
    edits.requests.append(dict(op="set_entry", entry=entry))
    edits.node("requirement", statement="The executable exits with code 42", targets=[entry],
               exit_code=42, retained=True)
    edits.node("module", name="api", functions=[fingerprint,advance], exports=[fingerprint,advance])
    boundary = edits.next_id
    edits.requests.append(dict(op="export_c_header", header="original.h", exports=[
        dict(symbol="fingerprint", function=fingerprint), dict(symbol="advance", function=advance)]))
    signed_seed = 0xfedcba98 - (1 << 32)
    for target, inputs, result in (
        (boundary, [signed_seed, [0x81,0x20,0x50]], signed_seed ^ 0x81),
        (boundary, [signed_seed, []], signed_seed ^ -1),
        (boundary+1, [{"size":4294967299}], {"size":4294967304}),
        (boundary+1, [{"size": str(2**64 - 2)}], {"size":3}),
    ):
        edits.requests.append(dict(op="insert", node=dict(kind="requirement",
            statement="Preserve the full-width C result", targets=[target],
            inputs=inputs, expected_result=result, retained=True)))
    request(binary, graph, "apply", dict(revision=0, edits=edits.requests[1:]))


def verify_archive_consumer(binary, archive, digest):
    client = archive.parent / "mizume-client"
    client.mkdir()
    archives = client / "archives"
    archives.mkdir()
    copyfile(archive, archives / f"{digest}.a")
    graph = client / "consumer.spg.json"
    edits = GraphEdits()
    pin = edits.node("native_archive", name="probe", sha256=digest)
    signature = dict(params=["size"], returns="size")
    imported = edits.node("c_import", symbol="advance", signature=signature, archive=dict(dependency=pin))
    offset = edits.node("parameter", name="offset", ty="size")
    returned = edits.node("unsafe_c_call", args=[edits.read(offset)], **{"import": imported})
    delegate = edits.node("function", name="delegated", params=[offset], returns="size", result=returned,
                          body=edits.node("block", statements=[]))
    edits.node("module", name="consumer", functions=[delegate], exports=[delegate])
    boundary = edits.node("c_export", symbol="delegated", function=delegate, signature=signature)
    cases = [
        edits.node("requirement", statement="Retain the archive's full-width size result",
                   targets=[boundary], retained=True, inputs=[{"size": argument}], expected_result={"size": result})
        for argument, result in ((4294967299, 4294967304), (str(2**64 - 2), 3))
    ]
    report = request(binary, graph, "deliver",
                     dict(revision=0, edits=edits.requests[1:], output=library_name("consumer"), artifact="dylib"),
                     env={**environ, "MIZUME_NATIVE_ARCHIVES": str(archives)})
    if report["artifact"]["status"] != "published" or report["verified_requirements"] != cases:
        raise ValueError(("the independent consumer could not use the pinned archive", report))
    return len(cases)


def exercise(binary, graph, arch):
    root = graph.parent
    before = graph.read_bytes()
    requirements = {}
    linux = sys.platform == "linux"
    library = "libprobe.so.1" if linux else library_name("probe")
    for kind, name in (("executable", "program"), ("dylib", library)):
        report = request(binary, graph, "deliver", dict(revision=1, edits=[], artifact=kind, output=name))
        if (report["revision"] != 1 or report["artifact"]["status"] != "published"
                or graph.read_bytes() != before):
            raise ValueError(("publishing the verified graph failed", report))
        artifact_architecture(root / name, arch)
        requirements[kind] = report["verified_requirements"]
    execute(root / "program", cwd=root, expected=42)
    request(binary, graph, "build", dict(artifact="object", output="probe.o"))
    artifact_architecture(root / "probe.o", arch)
    archive = root / "libprobe.a"
    packed = request(binary, graph, "build", dict(artifact="static_archive", output=archive.name))
    rebuilt = request(binary, graph, "build", dict(artifact="static_archive", output="rebuilt.a"))
    expected = sha256(archive.read_bytes()).hexdigest()
    if (packed["archive_sha256"] != expected or rebuilt["archive_sha256"] != expected
            or archive.read_bytes() != (root / "rebuilt.a").read_bytes() or graph.read_bytes() != before):
        raise ValueError("the static archive could not be reproduced from the committed graph")
    artifact_architecture(archive, arch)
    request(binary, graph, "build", dict(artifact="c_header", output="generated.h"))
    (root / "client.c").write_text(CLIENT)
    target = (f"--target={arch}-unknown-linux-gnu",) if linux else ("-arch", arch)
    for kind, package in (("dynamic", library), ("object", "probe.o"), ("archive", archive.name)):
        name = f"client-{kind}"
        execute("clang", *target, "-std=c17", "-Werror", "-include", "original.h",
                "client.c", package, DYNAMIC_RPATH, "-o", name, cwd=root)
        execute(root / name, cwd=root)
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(), revision=1,
                checked_requirements=requirements, executable_exit=42, native_cases_per_c_client=4,
                verified_archive_consumer_cases=verify_archive_consumer(binary, archive, expected),
                artifacts={name:sha256((root / name).read_bytes()).hexdigest()
                           for name in ("program", library, "probe.o", archive.name, "generated.h")})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--x86-64", type=Path)
    parser.add_argument("--snapshot", type=Path, help="use the exact snapshot exported by a prior run")
    parser.add_argument("--save-snapshot", type=Path)
    args = parser.parse_args()
    arch = artifact_architecture(args.binary.resolve())
    supported = {("darwin", "arm64"), ("darwin", "x86_64"), ("linux", "aarch64"), ("linux", "x86_64")}
    if (sys.platform, arch) not in supported:
        parser.error("need supported native target")
    selected = {arch: args.binary}
    if args.x86_64 is not None:
        if (sys.platform, arch) != ("darwin", "arm64"):
            parser.error("--x86-64 adds the second macOS build on an arm64 host")
        selected["x86_64"] = args.x86_64

    expected = args.snapshot.read_bytes() if args.snapshot else None
    with TemporaryDirectory(prefix="mizume-portable-artifacts-") as temporary:
        root = Path(temporary).resolve()
        reports = {}
        for arch, path in selected.items():
            folder = root / arch
            folder.mkdir()
            binary = path.resolve()
            graph = folder / "portable.spg.json"
            artifact_architecture(binary, arch)
            seed_graph(binary, graph)
            actual = graph.read_bytes()
            if expected is not None and actual != expected:
                raise ValueError("structural edits differed between targets")
            if expected is not None:
                graph.write_bytes(expected)
            expected = actual
            reports[arch] = exercise(binary, graph, arch)
        if len({row["artifacts"]["generated.h"] for row in reports.values()}) != 1:
            raise ValueError("the C interface differs between targets")
        if args.save_snapshot:
            with args.save_snapshot.open("xb") as snapshot:
                snapshot.write(expected)
        print(json.dumps(dict(spg_sha256=sha256(expected).hexdigest(), targets=reports),
                         indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
