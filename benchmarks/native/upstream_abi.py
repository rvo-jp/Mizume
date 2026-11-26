"""Check pinned upstream clients and compare their declarations with Mizume's scalar C export."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from benchmarks.migration.api_migration import GraphEdits, ROOT, submit

# Each check uses the release's own header for both the program and the type comparison.
CASES = {
    "cJSON": ("d348621ca93571343a56862df7de4ff3bc9b5667", "cJSON",
              {"cJSON_Parse": 1, "cJSON_GetObjectItemCaseSensitive": 2,
               "cJSON_GetNumberValue": 1, "cJSON_Delete": 1}, """
        cJSON *doc = cJSON_Parse("{\\"price\\":17}");
        if (!doc) return 2;
        double value = cJSON_GetNumberValue(cJSON_GetObjectItemCaseSensitive(doc, "price"));
        cJSON_Delete(doc);
        return value == (argc == 1 ? 17 : 18) ? 0 : 1;
    """),
    "xxHash": ("94e5f23e736f2bb67ebdf90727353e65344f9fc0", "xxhash", {"XXH32": 3}, """
        uint32_t value = XXH32("abc", 3, 0);
        return value == (argc == 1 ? UINT32_C(0x32d153ff) : 0) ? 0 : 1;
    """),
    "utf8proc": ("8ca6144c85c165987cb1c5d8395c7314e13d4cd7", "utf8proc", {"utf8proc_iterate": 3}, """
        const utf8proc_uint8_t yen[] = {0xc2, 0xa5};
        utf8proc_int32_t cp = 0;
        utf8proc_ssize_t consumed = utf8proc_iterate(yen, 2, &cp);
        return consumed == 2 && cp == (argc == 1 ? 0xa5 : 0x24) ? 0 : 1;
    """),
}


def output(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True, timeout=60).strip()


def outcomes(exe):
    statuses = [subprocess.run([exe, *args], timeout=5, check=False).returncode for args in ([], ["wrong"])]
    if statuses != [0, 1]:
        raise ValueError(f"consumer failed expected-value and negative checks: {statuses}")
    return statuses


def scalar_type(arity):
    return "int32_t (*)(" + (", ".join(["int32_t"] * arity) or "void") + ")"


def scalar_control(root, binary, arities):
    edits = GraphEdits()
    exports = []
    declarations = ["#include <stdint.h>"]
    tests = []
    for arity in sorted(arities):
        symbol = f"probe{arity}"
        params = edits.parameters(tuple(f"p{i}" for i in range(arity)))
        func = edits.function(symbol, params, edits.read(params[-1]) if params else edits.integer(0))
        exports.append(func)
        edits.node("c_export", symbol=symbol, function=func, arity=arity)
        args = ",".join(["int32_t"] * arity) or "void"
        declarations.append(f"extern int32_t {symbol}({args});")
        declarations.append(f'_Static_assert(__builtin_types_compatible_p(__typeof__(&{symbol}),'
                            f' {scalar_type(arity)}), "unexpected prototype");')
        values = ",".join(map(str, range(1, arity + 1)))
        tests.append(f"{symbol}({values}) == {arity}")
    edits.node("module", name="controls", functions=exports, exports=exports)
    graph = root / "control.spg.json"
    edits.commit(binary, graph)
    lib = root / "libprobe.dylib"
    submit(binary, graph, [{"op": "compile", "output": str(lib), "artifact": "dylib"}])
    client = root / "control.c"
    client.write_text("\n".join(declarations) + "\nint main(int argc, char **argv) { return !(argc == 1 && "
                      + " && ".join(tests) + "); }\n")
    exe = root / "control"
    output("clang", "-std=c17", "-Werror", client, lib, "-Wl,-rpath,@loader_path", "-o", exe)
    return outcomes(exe)


def inspect_release(project, checkout, directory):
    commit, base, symbols, body = CASES[project]
    if output("git", "rev-parse", "HEAD", cwd=checkout) != commit or output("git", "status", "--porcelain", cwd=checkout):
        raise ValueError(f"{project} needs a clean checkout at {commit}")
    library = directory / f"lib{base}.dylib"
    prefix = f'#include <stdint.h>\n#include "{base}.h"\n'
    output("clang", "-std=c99", "-O2", "-dynamiclib", checkout / (base + ".c"),
           "-Wl,-install_name,@rpath/" + library.name, "-o", library)
    source = directory / "client.c"
    source.write_text(prefix + "int main(int argc, char **argv) {\n" + body + "}\n")
    client = directory / "client"
    obj = directory / "client.o"
    output("clang", "-std=c17", "-Werror", "-I", checkout, "-c", source, "-o", obj)
    output("clang", obj, library, "-Wl,-rpath,@loader_path", "-o", client)
    statuses = outcomes(client)
    # Ask Clang about actual C types. A matching linker name cannot check a C prototype.
    types = directory / "types.c"
    statements = [f'printf("%d\\n", __builtin_types_compatible_p(__typeof__(&{symbol}), {scalar_type(arity)}));'
                  for symbol, arity in symbols.items()]
    types.write_text(prefix + "#include <stdio.h>\nint main(void) {\n" + "\n".join(statements) + "\n}\n")
    probe = directory / "types"
    output("clang", "-std=c17", "-Werror", "-I", checkout, types, "-o", probe)
    matches = list(map(int, output(probe).splitlines()))
    if any(match not in (0, 1) for match in matches):
        raise ValueError("unexpected type comparison")
    return {"project": project, "commit": commit, "client_exits": statuses,
            "matches_scalar_export": dict(zip(symbols, map(bool, matches), strict=True))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkouts", type=Path, help="parent of clean cJSON, xxHash, utf8proc Git checkouts")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        arities = {arity for _, _, symbols, _ in CASES.values() for arity in symbols.values()}
        print(json.dumps({"mizume_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                          "clang": output("clang", "--version").splitlines()[0],
                          "scalar_control_arities": sorted(arities),
                          "scalar_control_exits": scalar_control(root, binary, arities)}))
        for name in CASES:
            directory = root / name
            directory.mkdir()
            print(json.dumps(inspect_release(name, (args.checkouts / name).resolve(), directory)), flush=True)


if __name__ == "__main__":
    main()
