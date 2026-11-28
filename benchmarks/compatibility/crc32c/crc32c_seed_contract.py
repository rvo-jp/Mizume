"""Replay a seed-policy repair on the pinned CRC32C source build matrix."""
from argparse import ArgumentParser
import json
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.compatibility.crc32c.crc32c_adoption import UPSTREAM, checksum
from benchmarks.migration.semantic_identity import calls, span, symbol, unwrap


TAG = b'clang::annotate("mizume.policy:crc-seeded")'
CANDIDATE = b"ExtendSeeded"
LEVELS = ("c++11", "c++17")


def replace_once(data, before, after):
    if data.count(before) != 1:
        raise ValueError(f"expected one source location for {before!r}")
    return data.replace(before, after)


def execute(*args, **kwargs):
    result = subprocess.run(args, capture_output=True, timeout=60, **kwargs)
    if result.returncode != 0:
        raise ValueError(f"{args[0]} failed: {result.stderr.decode(errors='replace')}")
    return result.stdout


def roots(data):
    decoder = json.JSONDecoder()
    while data := data.lstrip():
        node, offset = decoder.raw_decode(data)
        yield node
        data = data[offset:]


def derive(header, source, level, *, markers):
    process = execute("clang++", f"-std={level}", "-fsyntax-only", "-I", str(header.parents[1]),
                      "-Xclang", "-ast-dump=json", "-Xclang", "-ast-dump-filter=crc32c::", source)
    contents = header.read_bytes()
    functions = [node for node in roots(process.decode())
                 if node["kind"] == "FunctionDecl" and Path(node.get("loc", {}).get("file", "")) == header]
    intended = []
    for declaration in functions:
        if markers:
            for attr in declaration.get("inner", []):
                if attr["kind"] == "AnnotateAttr":
                    first, last = span(attr)
                    if contents[first:last] == TAG:
                        intended.append(declaration)
        elif declaration["name"] == "Extend":
            intended.append(declaration)
    if len(intended) != 1:
        raise ValueError(f"the contract target is missing or ambiguous in {level}")
    anchor = intended[0]
    results = {}
    for fn in functions:
        if fn["name"] != "Crc32c":
            continue
        parameters = fn["type"]["qualType"]
        body, = [item for item in fn["inner"] if item["kind"] == "CompoundStmt"]
        for site in calls(body):
            callee, *arguments = site["inner"]
            if symbol(callee) != anchor["id"]:
                continue
            if len(arguments) != 3:
                raise ValueError("expected seed, data and length")
            seed = unwrap(arguments[0])
            if seed["kind"] != "IntegerLiteral" or parameters in results:
                raise ValueError("the default seed must be a single direct literal")
            first, last = span(seed)
            literal = int(seed["value"])
            if not contents[first:last].isdigit():
                raise ValueError("the seed is a macro or has an unsupported spelling")
            results[parameters] = (literal, first, last)
    return anchor["name"], results


def seed_policy(root):
    header = root / "upstream/include/crc32c/crc32c.h"
    core = root / "upstream/src/crc32c.cc"
    originals = (header.read_bytes(), core.read_bytes())
    header_old = replace_once(originals[0], b"uint32_t Extend(uint32_t", b"[["
                              + TAG + b"]] uint32_t Extend(uint32_t")
    header.write_bytes(header_old)
    current = {level: derive(header, root / "probe.cc", level, markers=True) for level in LEVELS}
    assert all(name == "Extend" and len(cases) == 2 for name, cases in current.values())
    header_new = replace_once(header_old, b"]] uint32_t Extend(uint32_t",
                              b"]] uint32_t " + CANDIDATE + b"(uint32_t")
    signature = b"uint32_t ExtendSeeded(uint32_t crc, const uint8_t* data, size_t count);"
    header_new = replace_once(header_new, signature, signature + b"\nuint32_t Extend(uint32_t crc, const uint8_t* data, size_t count);")
    assert header_new.count(b"return Extend(0, ") == 2
    header_new = header_new.replace(b"return Extend(0, ", b"return ExtendSeeded(0, ")
    header_new = replace_once(header_new,
        b"Crc32c(const std::string_view& string_view) {\n  return Crc32c(",
        b"Crc32c(const std::string_view& string_view) {\n  return ExtendSeeded(1, ")
    header.write_bytes(header_new)
    new_core = replace_once(originals[1], b"uint32_t Extend(uint32_t crc", b"uint32_t ExtendSeeded(uint32_t crc")
    new_core = replace_once(new_core, b'extern "C" uint32_t crc32c_extend(',
        b"uint32_t Extend(uint32_t crc, const uint8_t* data, size_t count) {\n"
        b"  return ExtendSeeded(crc, data, count);\n}\n\n"
        b'extern "C" uint32_t crc32c_extend(')
    core.write_bytes(new_core)
    return header


BYTES_CLIENT = r'''
#include "crc32c/crc32c.h"
#include <cstdio>
#include <string>
int main() {
  const char embedded[]{'M', 0, 'Z', 0x7f, 0, 'E'};
  const auto* bytes = reinterpret_cast<const uint8_t*>(embedded);
  for (std::size_t length = 0; length <= sizeof(embedded); ++length) {
    std::printf("%u %u %u %u\n", crc32c::Crc32c(bytes, length),
        crc32c::Crc32c(embedded, length), crc32c::Crc32c(std::string(embedded, length)),
        crc32c::Extend(0x10203040, bytes, length));
  }
}
'''
VIEWS_CLIENT = r'''
#include "crc32c/crc32c.h"
#include <cstdio>
#include <string_view>
int main() {
  const char embedded[]{'M', 0, 'Z', 0x7f, 0, 'E'};
  for (std::size_t length = 0; length <= sizeof(embedded); ++length) {
    std::printf("%u\n", crc32c::Crc32c(std::string_view(embedded, length)));
  }
}
'''
C_CLIENT = r'''
#include "crc32c/crc32c.h"
#include <stdio.h>
int main(void) {
  const uint8_t embedded[] = {'M', 0, 'Z', 0x7f, 0, 'E'};
  for (size_t length = 0; length <= sizeof(embedded); ++length) {
    printf("%u %u\n", crc32c_value(embedded, length), crc32c_extend(0x10203040, embedded, length));
  }
}
'''


def native_matrix(root, sources):
    execute("cmake", "--build", root / "build", "--target", "crc32c", "-j2")
    include = root / "upstream/include"
    library = root / "build/libcrc32c.a"
    executable = root / "grader"
    expected = [(checksum(0, b"M\0Z\x7f\0E"[:length]), checksum(0x10203040, b"M\0Z\x7f\0E"[:length]))
                for length in range(7)]
    outcomes = {}
    for filename, standards in sources.items():
        for dialect in standards:
            source = root / filename
            if filename.endswith(".c"):
                obj = root / "c-client.o"
                execute("clang", f"-std={dialect}", "-O2", "-I", include, "-c", source, "-o", obj)
                execute("clang++", obj, library, "-o", executable)
            else:
                execute("clang++", f"-std={dialect}", "-O2", "-I", include, source, library, "-o", executable)
            result = [[int(val) for val in row.split()] for row in execute(executable).splitlines()]
            if len(result) != len(expected):
                raise ValueError("incomplete native check")
            wanted = ([[a, a, a, b] for a, b in expected] if filename == "bytes_client.cc"
                      else [[a] for a, _ in expected] if filename == "views_client.cc"
                      else [[a, b] for a, b in expected])
            assert all(len(row) == len(answer) for row, answer in zip(result, wanted))
            passes = sum(actual == correct for row, answer in zip(result, wanted)
                         for actual, correct in zip(row, answer))
            outcomes[f"{filename}:{dialect}"] = (passes, sum(map(len, wanted)))
    return outcomes


def replay(root):
    (root / "probe.cc").write_text('#include "crc32c/crc32c.h"\n')
    (root / "bytes_client.cc").write_text(BYTES_CLIENT)
    (root / "views_client.cc").write_text(VIEWS_CLIENT)
    (root / "c_client.c").write_text(C_CLIENT)
    manifests = {"bytes_client.cc": ("c++11", "c++17"), "views_client.cc": ("c++17",), "c_client.c": ("c11",)}
    baseline = native_matrix(root, manifests)
    assert all(ok == total for ok, total in baseline.values())
    header = seed_policy(root)
    fixture = header.read_bytes()
    rows = {}
    repairs = set()
    for filename, levels in manifests.items():
        for level in levels:
            if not level.startswith("c++"):
                continue
            changed_target, sites = derive(header, root / filename, level, markers=True)
            old_target, wrong_sites = derive(header, root / filename, level, markers=False)
            assert changed_target == "ExtendSeeded" and old_target == "Extend" and not wrong_sites
            outcomes = {name: value for name, (value, _, _) in sites.items()}
            rows[f"{filename}:{level}"] = outcomes
            if level == "c++11":
                assert len(outcomes) == 2 and set(outcomes.values()) == {0}
            else:
                assert len(outcomes) == 3 and sorted(outcomes.values()) == [0, 0, 1]
            repairs.update((first, last) for value, first, last in sites.values() if value != 0)
    assert len(repairs) == 1
    faulty = native_matrix(root, manifests)
    assert faulty == {**baseline, "views_client.cc:c++17": (0, 7)}
    (first, last), = repairs
    header.write_bytes(fixture[:first] + b"0" + fixture[last:])
    repaired = native_matrix(root, manifests)
    assert repaired == baseline
    return dict(anchor="ExtendSeeded", old_name_has_matches=False, seeds=rows, unique_repairs=len(repairs),
                baseline_checks=baseline, faulty_checks=faulty, repaired_checks=repaired)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="local Google CRC32C Git repository")
    args = parser.parse_args()
    with TemporaryDirectory() as path:
        root = Path(path).resolve()
        source = root / "upstream"
        source.mkdir()
        snapshot = execute("git", "-C", args.repository.resolve(), "archive", UPSTREAM)
        execute("tar", "-xf", "-", "-C", source, input=snapshot)
        execute("cmake", "-S", source, "-B", root / "build", "-DCMAKE_BUILD_TYPE=Release",
                "-DCRC32C_BUILD_TESTS=OFF", "-DCRC32C_BUILD_BENCHMARKS=OFF", "-DCRC32C_USE_GLOG=OFF")
        report = replay(root)
    print(json.dumps(dict(host=f"{platform.system()} {platform.machine()}",
                          compiler=execute("clang++", "--version").decode().splitlines()[0],
                          upstream=UPSTREAM, **report), indent=2))


if __name__ == "__main__":
    main()
