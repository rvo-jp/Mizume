"""Find and exercise the statement preparation policy introduced in SQLite 3.20.0."""

from argparse import ArgumentParser
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shutil import which
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from benchmarks.compatibility.zlib.zlib_count_contract import command


RELEASES = {
    "3.19.3": ("3190300", "130185efe772a7392c5cecb4613156aba12f37b335ef91e171c345e197eabdc1"),
    "3.20.0": ("3200000", "208780b3616f9de0aeb50822b7a8f5482f6515193859e91ed61637be6ad74fd4"),
}
OLD, NEW = RELEASES
PROBE = Path(__file__).with_name("sqlite_prepare_probe.c").resolve()
OLD_MODES = ("legacy", "v2", "v2_wide", "exec", "get_table", "fts3", "fts5", "rtree")
NEW_MODES = ("v3_default", "v3_persistent", "v3_wide_persistent")
EXTENSIONS = ("fts3", "fts5", "rtree")
ADDITIONAL_MODES = ("fts3_column", "fts5_rank", "fts5_merge")
DEFINITION = re.compile(r"^define ([^@\n]*)@([\w.$]+)\(", re.MULTILINE)
CALL = re.compile(r"\bcall [^@\n]*@([\w.$]+)\(")
COMMON = "sqlite3LockAndPrepare"
FLAG = "SQLITE_PREPARE_PERSISTENT"
V3 = "sqlite3_prepare_v3"
OLD_V2_CALL = "sqlite3LockAndPrepare(db,zSql,nBytes,SQLITE_PREPARE_SAVESQL,0,"
PERSISTENT_CALL = re.compile(r"(sqlite3_prepare_v3\([^,]+,[^,]+,\s*-1,\s*)" + FLAG + "(?=,)")


def checkout(sources, directory, version):
    tag, digest = RELEASES[version]
    name = f"sqlite-amalgamation-{tag}"
    archive = sources / f"{name}.zip"
    if sha256(archive.read_bytes()).hexdigest() != digest:
        raise ValueError(f"{archive.name} does not match the archived release")
    directory.mkdir()
    with ZipFile(archive) as zipped:
        for file in ("sqlite3.c", "sqlite3.h"):
            (directory / file).write_bytes(zipped.read(f"{name}/{file}"))
    return directory / "sqlite3.c"


def pinned_archive_for_fixture(root, archives, fixture):
    upstream = checkout(archives, root / NEW, NEW)
    objects = []
    for source in (upstream, fixture):
        output = root / (source.stem + ".o")
        command(["clang", "-std=gnu17", "-DSQLITE_OMIT_LOAD_EXTENSION",
                 "-O2", "-fPIC", "-fvisibility=hidden", "-I", upstream.parent,
                 "-c", source, "-o", output], root)
        objects.append(output)
    archive = root / "sqlite.a"
    command(["ar", "rcs", archive, *objects], root)
    digest = sha256(archive.read_bytes()).hexdigest()
    return archive.rename(root / (digest + ".a"))


def compiler_args():
    return ["clang", "-std=gnu17", "-O0", "-DSQLITE_ENABLE_FTS3", "-DSQLITE_ENABLE_FTS5",
            "-DSQLITE_ENABLE_RTREE", "-DSQLITE_OMIT_LOAD_EXTENSION"]


def direct_calls(source):
    ir = command([*compiler_args(), "-S", "-emit-llvm", source, "-o", "-"], source.parent).decode()
    starts = list(DEFINITION.finditer(ir))
    public = set()
    outgoing = {}
    for start, end in zip(starts, [*starts[1:], None], strict=True):
        linkage, name = start.groups()
        if name.startswith("sqlite3_") and not {"internal", "private"} & set(linkage.split()):
            public.add(name)
        end_of_body = ir.index("\n}", start.end(), end.start() if end else len(ir))
        outgoing[name] = set(CALL.findall(ir[start.end():end_of_body]))
    return public, outgoing


def upstream_paths(public, outgoing):
    incoming = defaultdict(set)
    for caller, callees in outgoing.items():
        for callee in callees:
            incoming[callee].add(caller)
    routes = {COMMON: [COMMON]}
    todo = [COMMON]
    for callee in todo:
        for caller in sorted(incoming[callee]):
            if caller not in routes:
                routes[caller] = [caller, *routes[callee]]
                todo.append(caller)
    return {name: routes[name] for name in sorted(public & routes.keys())}


def build(source, label):
    output = source.parent / f"{label}-probe"
    platform_libs = [] if sys.platform == "darwin" else ["-lm", "-pthread"]
    command([*compiler_args(), "-fprofile-instr-generate", "-fcoverage-mapping", "-I", source.parent,
             source, PROBE, *platform_libs, "-o", output], source.parent)
    return output


def llvm_tool(name, directory):
    path = which(name)
    if path:
        return path
    if sys.platform == "darwin":
        return command(["xcrun", "--find", name], directory).decode().strip()
    raise ValueError(f"install {name} with Clang")


def observe(probe, modes, *, followed=()):
    directory = probe.parent
    profdata, cov = (llvm_tool(name, directory) for name in ("llvm-profdata", "llvm-cov")) if followed else (None, None)
    rows = {}
    for mode in modes:
        raw = directory / f"{probe.name}-{mode}.profraw"
        env = {**os.environ, "LLVM_PROFILE_FILE": str(raw)}
        row = json.loads(command([probe, mode], directory, env=env))
        if followed:
            data = raw.with_suffix(".profdata")
            command([profdata, "merge", "-sparse", raw, "-o", data], directory)
            report = json.loads(command([cov, "export", probe, "-instr-profile", data,
                                         "-skip-expansions"], directory))
            row["function_entries"] = {entry["name"].rsplit(":", 1)[-1]: entry["count"]
                           for obj in report["data"] for entry in obj["functions"]
                           if entry["count"] and entry["name"].rsplit(":", 1)[-1] in followed}
        rows[mode] = row
    return rows


def variants(source):
    text = source.read_text()
    if text.count(OLD_V2_CALL) != 1:
        raise ValueError("the historical UTF-8 v2 call was not uniquely identified")
    wrong = source.with_name("sqlite3-wrong-v2.c")
    wrong.write_text(text.replace(OLD_V2_CALL, OLD_V2_CALL.replace("SAVESQL,", f"SAVESQL|{FLAG},")))
    restored = source.with_name("sqlite3-extension-flags-zero.c")
    reverted, count = PERSISTENT_CALL.subn(r"\g<1>0", text)
    if not count:
        raise ValueError("no internal persistent preparation sites")
    restored.write_text(reverted)
    return wrong, restored, count


def compare(root, upstream):
    sources = {version: checkout(upstream, root / version, version) for version in RELEASES}
    graphs = {version: direct_calls(source) for version, source in sources.items()}
    paths = {version: upstream_paths(*graph) for version, graph in graphs.items()}
    before, after = (graphs[version][1] for version in (OLD, NEW))
    v3_callers = sorted(name for name, callees in after.items() if V3 in callees)
    assert v3_callers and V3 not in before
    changed = {name: dict(old=sorted(before.get(name, set()) & {"sqlite3_prepare", "sqlite3_prepare_v2"}),
                          new=V3) for name in v3_callers}
    assert V3 in paths[NEW] and "sqlite3_prepare16_v3" in paths[NEW]
    assert "sqlite3_get_table" in paths[OLD] and "sqlite3_get_table" in paths[NEW]

    base = observe(build(sources[OLD], "old"), OLD_MODES)
    candidate = observe(build(sources[NEW], "new"), (*OLD_MODES, *NEW_MODES, *ADDITIONAL_MODES),
                        followed=[V3, *v3_callers])
    wrong, restored, restored_calls = variants(sources[NEW])
    faulty = observe(build(wrong, "wrong-v2"), ("legacy", "v2", "v2_wide", "exec", "get_table"))
    restored_slots = observe(build(restored, "restored"), EXTENSIONS)
    assert all(row["value"] == 42 for runs in (base, candidate, faulty, restored_slots) for row in runs.values())
    assert candidate["v3_default"]["held_lookaside_slots"] == candidate["v2"]["held_lookaside_slots"] > 0
    for mode in ("v3_persistent", "v3_wide_persistent"):
        assert candidate[mode]["held_lookaside_slots"] == 0
    assert faulty["v2"]["held_lookaside_slots"] == 0
    assert faulty["v2_wide"] == {k: v for k, v in candidate["v2_wide"].items() if k != "function_entries"}
    for mode in ("exec", "get_table"):
        assert faulty[mode]["peak_lookaside_slots"] < candidate[mode]["peak_lookaside_slots"]
    for mode in EXTENSIONS:
        assert candidate[mode]["function_entries"][V3] > 0
        assert restored_slots[mode]["peak_lookaside_slots"] >= candidate[mode]["peak_lookaside_slots"]

    def observed_callers(modes):
        return sorted({name for mode in modes for name in candidate[mode]["function_entries"]} & set(v3_callers))

    initial_coverage = observed_callers(EXTENSIONS)
    expanded_coverage = observed_callers((*EXTENSIONS, *ADDITIONAL_MODES))
    assert len(initial_coverage) < len(expanded_coverage)
    assert expanded_coverage == v3_callers
    return dict(direct_public_paths=paths, callers_switched_to_v3=changed,
                observed_internal_callers=dict(initial=initial_coverage, expanded=expanded_coverage),
                native={OLD: base, NEW: candidate, "wrong_utf8_v2": faulty},
                internal_persistent_calls_cleared=dict(sites=restored_calls, observables=restored_slots))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-prepare-") as name:
        result = compare(Path(name).resolve(), args.archives.resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
