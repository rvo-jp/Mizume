"""Issue the persisted numeric C boundary and link its SQLite extension."""
import argparse
import json
from pathlib import Path
from subprocess import run
import sys

from benchmarks.native.parquet_cents.numeric import Edits, build_numeric
from benchmarks.support import call

from .sum import sum_exports


def build(compiler, work, sqlite_headers):
    work.mkdir()
    graph = work / "cents.spg.json"
    edits = Edits()
    _, accumulate, write = build_numeric(edits)
    sum_exports(edits, accumulate, write)
    edits.commit(compiler, graph)
    for mode, name in (("c_header", "cents.h"), ("static_archive", "cents.a")):
        tool = "build" if mode == "c_header" else "deliver"
        options = dict(revision=1, artifact=mode, output=name)
        if tool == "deliver":
            options["edits"] = []
        reply, result = call(compiler, graph, tool, options)
        if reply["isError"]:
            raise ValueError(result)
    assert len(result["verified_requirements"]) == 41, result
    suffix = "dylib" if sys.platform == "darwin" else "so"
    wrappers = Path(__file__).parent
    flags = ["-O3", "-Wall", "-Wextra", "-Werror", "-fPIC", "-fvisibility=hidden", "-I", work]
    bridge = work / "extension.o"
    headers = ["-I", sqlite_headers] if sqlite_headers is not None else []
    run(["clang", "-std=c17", *flags, *headers, "-c", wrappers / "extension.c", "-o", bridge], check=True)
    control = work / "control.o"
    run(["clang++", "-std=c++20", *flags, "-c", wrappers / "control.cpp", "-o", control], check=True)
    exports = ("-Wl,-exported_symbol,_sqlite3_auditcents_init" if sys.platform == "darwin"
               else "-Wl,--exclude-libs,ALL")
    issued = {}
    for name, code in (("mizume", work / "cents.a"), ("cpp", control)):
        output = work / f"auditcents-{name}.{suffix}"
        run(["clang++", "-shared", exports, bridge, code, "-o", output], check=True)
        issued[name] = str(output)
    return dict(extensions=issued, checked=len(result["verified_requirements"]),
                library_sha256=result["artifact"]["sha256"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda name: Path(name).resolve())
    parser.add_argument("work", type=lambda name: Path(name).resolve())
    parser.add_argument("--sqlite-headers", type=lambda name: Path(name).resolve())
    print(json.dumps(build(**vars(parser.parse_args())), indent=2))
