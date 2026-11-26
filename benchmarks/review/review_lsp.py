"""Trace the archived XXH32 rotation change to its public callers with language servers."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
import tempfile
from time import monotonic
from urllib.parse import unquote, urlparse

from benchmarks.migration.api_migration import ROOT
from benchmarks.recovery.history_patch_controls import history
from benchmarks.agents.lsp_query import query
from benchmarks.migration.migration_replay import restore
from benchmarks.review.review_xxhash import existing_unit
from benchmarks.xxhash.xxhash_history_controls import CRATE, inject_control_fault

BOUNDARIES = {"XXH32", "XXH32_unseeded", "XXH32_record"}


def declaration(source, arm):
    text = source.read_text()
    pattern = (r"\bfn\s+(round)\(" if arm == "rust"
               else r"\bxxh_u32\s+(XXH32_round)\s*\(")
    match, = re.finditer(pattern, text)
    start = match.start(1)
    line = text.count("\n", 0, start)
    last_break = text.rfind("\n", 0, start)
    column = len(text[last_break + 1:start].encode("utf-16-le")) // 2
    return line, column


def rust_mir(project, output):
    """Expand the direct calls in the two pinned Rust crates after macro expansion."""
    shared = ("--emit=link,mir", "--out-dir", str(output))
    subprocess.run(["rustc", "--crate-type=rlib", "--crate-name", "xxhash_rust", "--edition=2018",
                    "--cfg", 'feature="xxh32"', *shared, f"{CRATE}/src/lib.rs"],
                   cwd=project, check=True, capture_output=True, timeout=30)
    subprocess.run(["rustc", "--crate-type=cdylib", "--crate-name", "xxhash_api", "--edition=2021",
                    "--extern", f"xxhash_rust={output / 'libxxhash_rust.rlib'}",
                    "--emit=mir", "--out-dir", str(output), "src/lib.rs"],
                   cwd=project, check=True, capture_output=True, timeout=30)
    consumers = defaultdict(set)
    definition = re.compile(r"^fn ([^(]+)\(")
    invocation = re.compile(r"^\s+_\d+ = ([\w:]+)\(")
    for name in ("xxhash_rust.mir", "xxhash_api.mir"):
        owner = None
        for line in (output / name).read_text().splitlines():
            function = definition.match(line)
            if function:
                owner = function[1]
            elif line == "}":
                owner = None
            elif owner is not None and (call := invocation.match(line)):
                consumers[call[1]].add(owner)
    root = "xxh32_common::round"
    if root not in consumers:
        raise ValueError("emitted MIR lacks a direct dependency on the selected function")
    visited = {root}
    pending = [root]
    while pending:
        for parent in consumers[pending.pop()]:
            if parent not in visited:
                visited.add(parent)
                pending.append(parent)
    boundaries = sorted(BOUNDARIES & visited)
    if set(boundaries) != BOUNDARIES:
        raise ValueError("the pinned MIR calibration did not find all public direct-call paths")
    version = subprocess.check_output(["rustc", "--version"], text=True, timeout=5).strip()
    return {"compiler": version, "public_boundaries": boundaries,
            "main_callers": sorted(consumers[root]), "expanded_symbols": len(visited)}


def observe(arm, server):
    version = subprocess.check_output([server, "--version"], text=True, timeout=5).splitlines()[0]
    with tempfile.TemporaryDirectory(prefix="review-lsp-") as directory:
        folder = Path(directory).resolve()
        _, _, accepted = history(arm, folder / "archives")
        project = folder / "working"
        restore(ROOT / "docs/measurements" / f"integrated-maintenance-{arm}.sources", accepted, project)
        source, rotation = existing_unit(arm, project)
        inject_control_fault(source, rotation)
        if arm == "rust":
            opened = (project / "src/lib.rs", project / CRATE / "src/xxh32.rs")
        else:
            opened = (project / "xxhash.c", project / "unseeded.cpp")
            database = [
                {"directory": str(project), "file": str(path),
                 "arguments": ["clang++", "-x", "c++", "-std=c++17", "-O2", "-c", str(path)]}
                for path in opened
            ]
            database.append({"directory": str(project), "file": str(source),
                             "arguments": ["clang++", "-x", "c++-header", "-std=c++17",
                                           "-DXXH_STATIC_LINKING_ONLY", "-DXXH_IMPLEMENTATION",
                                           "-c", str(source)]})
            (project / "compile_commands.json").write_text(json.dumps(database))
        position = declaration(source, arm)
        started = monotonic()
        observed = query(project, source, server, "callHierarchy", *position,
                         minimum=2 if arm == "rust" else 0, open_files=opened)
        seconds = monotonic() - started
        calls = []
        for row in observed:
            item = row["item"]
            path = Path(unquote(urlparse(item["uri"]).path))
            relative = str(path.relative_to(project)) if path.is_relative_to(project) else "<external>"
            name = item["name"].split("(", 1)[0].rsplit("::", 1)[-1]
            calls.append({"name": name, "file": relative,
                          "incoming": [call["from"]["name"] for call in row["incoming"]]})
        names = {row["name"] for row in calls if row["file"] != "<external>"}
        result = {"arm": arm, "server": version, "root": [str(source.relative_to(project)), *position],
                  "expanded_symbols": len(observed), "seconds": round(seconds, 6),
                  "public_boundaries": sorted(names & BOUNDARIES), "unobserved": sorted(BOUNDARIES - names),
                  "calls": calls}
        if arm == "rust":
            result["compiler_control"] = rust_mir(project, folder)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust-analyzer")
    parser.add_argument("--clangd")
    args = parser.parse_args()
    if not args.rust_analyzer and not args.clangd:
        parser.error("give at least one language server path")
    for arm, server in (("rust", args.rust_analyzer), ("cpp", args.clangd)):
        if server:
            print(json.dumps(observe(arm, server), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
