"""Build and execute one compatible SPG on both supported macOS architectures."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits, ROOT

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


def execute(binary, *args, cwd, data=None, expected=0):
    result = subprocess.run([binary,*args],cwd=cwd,input=data,capture_output=True,timeout=60)
    if result.returncode != expected:
        raise ValueError((binary, args, result.returncode, result.stdout, result.stderr))
    return result.stdout


def request(binary, graph, tool, args):
    return json.loads(execute(binary, "call", graph.name, tool, "-",
                              cwd=graph.parent, data=json.dumps(args).encode()))


def artifact_architecture(path, expected):
    found = execute("lipo", "-archs", path.name, cwd=path.parent).decode().strip()
    if found != expected:
        raise ValueError((path, found, expected))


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
        (boundary+1, [{"size":2**64-2}], {"size":3}),
    ):
        edits.requests.append(dict(op="insert", node=dict(kind="requirement",
            statement="Preserve the full-width C result", targets=[target],
            inputs=inputs, expected_result=result, retained=True)))
    request(binary, graph, "apply", dict(revision=0, edits=edits.requests[1:]))


def exercise(binary, graph, arch):
    root = graph.parent
    before = graph.read_bytes()
    requirements = {}
    for kind, name in (("executable","program"),("dylib","probe.dylib")):
        report = request(binary, graph, "deliver", dict(revision=1, edits=[], artifact=kind, output=name))
        if (report["revision"] != 1 or report["artifact"]["status"] != "published"
                or graph.read_bytes() != before):
            raise ValueError(("publishing the verified graph failed", report))
        artifact_architecture(root / name, arch)
        requirements[kind] = report["verified_requirements"]
    execute(root / "program", cwd=root, expected=42)
    request(binary, graph, "build", dict(artifact="object", output="probe.o"))
    artifact_architecture(root / "probe.o", arch)
    request(binary, graph, "build", dict(artifact="c_header", output="generated.h"))
    (root / "client.c").write_text(CLIENT)
    for kind, package in (("dynamic","probe.dylib"),("static","probe.o")):
        name = f"client-{kind}"
        execute("clang", "-arch", arch, "-std=c17", "-Werror", "-include", "original.h",
                "client.c", package, "-Wl,-rpath,@loader_path", "-o", name, cwd=root)
        execute(root / name, cwd=root)
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(), revision=1,
                checked_requirements=requirements, executable_exit=42, native_cases_per_c_client=4,
                artifacts={name:sha256((root / name).read_bytes()).hexdigest()
                           for name in ("program","probe.dylib","probe.o","generated.h")})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--arm64", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--x86-64", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-macos-architectures-") as temporary:
        root = Path(temporary).resolve()
        reports = {}
        snapshots = {}
        for arch, selected in (("arm64",args.arm64),("x86_64",args.x86_64)):
            folder = root / arch
            folder.mkdir()
            binary = selected.resolve()
            graph = folder / "portable.spg.json"
            artifact_architecture(binary, arch)
            seed_graph(binary, graph)
            reports[arch] = exercise(binary, graph, arch)
            snapshots[arch] = graph.read_bytes()
        if snapshots["arm64"] != snapshots["x86_64"]:
            raise ValueError("structural edits differed between architectures")
        if reports["arm64"]["artifacts"]["generated.h"] != reports["x86_64"]["artifacts"]["generated.h"]:
            raise ValueError("the C interface differs between architectures")
        print(json.dumps(dict(spg_sha256=sha256(snapshots["arm64"]).hexdigest(),
                              targets=reports),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
