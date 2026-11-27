"""Replay the addition of per-instance allocators against three real libdeflate releases."""

import argparse
import json
from pathlib import Path
from platform import machine, system
from tempfile import TemporaryDirectory

from benchmarks.compatibility.libdeflate_resource import LINUX, RELEASES as SCOPED_RELEASES, build, command


RELEASES = {"v1.18": "495fee110ebb48a5eb63b75fd67e42b2955871e2", **SCOPED_RELEASES}
PROBE = Path(__file__).with_name("libdeflate_allocator_probe.c").resolve()
CPP = """
#include "libdeflate.h"

extern "C" libdeflate_compressor *select_allocator(int level, void *(*allocate)(size_t), void (*release)(void *)) {
    const libdeflate_options options{sizeof(libdeflate_options), allocate, release};
    return libdeflate_alloc_compressor_ex(level, &options);
}
"""
RUST = """
use std::ffi::{c_int, c_void};

type Allocate = unsafe extern "C" fn(usize) -> *mut c_void;
type Release = unsafe extern "C" fn(*mut c_void);

#[repr(C)]
struct Options {
    sizeof_options: usize,
    malloc_func: Allocate,
    free_func: Release,
}

unsafe extern "C" {
    fn libdeflate_alloc_compressor_ex(level: c_int, options: *const Options) -> *mut c_void;
}

#[unsafe(no_mangle)]
pub extern "C" fn select_allocator(level: c_int, allocate: Allocate, release: Release) -> *mut c_void {
    let options = Options { sizeof_options: size_of::<Options>(), malloc_func: allocate, free_func: release };
    unsafe { libdeflate_alloc_compressor_ex(level, &options) }
}
"""


def probe(root, headers, library, arm):
    arguments = []
    if arm != "c":
        suffix, source, compiler = (("cc", CPP, ["clang++", "-std=c++17", "-I", headers, "-c"])
                                    if arm == "cpp" else
                                    ("rs", RUST, ["rustc", "--edition=2024", "--crate-type=lib",
                                                  "--emit=obj", "-C", "panic=abort"]))
        adapter = root / f"allocator-{arm}.{suffix}"
        object_file = adapter.with_suffix(".o")
        adapter.write_text(source)
        command([*compiler, "-O2" if arm == "cpp" else "-O", adapter, "-o", object_file], root)
        arguments = ["-DSOURCE_CONTROL=1", object_file]
    executable = root / f"allocator-{arm}"
    command(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", headers, PROBE,
             *arguments, library, "-lz", *(["-lm"] if LINUX else []), "-o", executable], root)
    return executable


def run_policy(executable, mode):
    results = {}
    for limit in ("allow", "deny"):
        row = json.loads(command([executable, mode, limit], executable.parent))
        granted = limit == "allow"
        if (row["attempts_during_use"] or row["wrong_releases"]
                or any(ledger["live"] or ledger["allocated"] != ledger["freed"] for ledger in row["ledgers"])
                or row["round_trips"] != [9 * acquired for acquired in row["acquired"]]):
            raise ValueError("all acquired resources must round-trip and release through the owning callback", row)
        row["contract_passed"] = (row["routes"] == [1, 2, 1]
                                  and row["acquired"] == [True, granted, True]
                                  and bool(row["private_released_first"]))
        known_negative = {"default": ([1, 1, 1], [True, True, True]),
                          "global": ([2, 2, 2], [granted] * 3)}
        if mode in known_negative and (row["routes"], row["acquired"]) != known_negative[mode]:
            raise ValueError("the negative controls must fail for the predicted allocation mismatch", row)
        if row["contract_passed"] != (mode in ("routed", "scoped")):
            raise ValueError("unexpected allocator scope outcome", mode, limit, row)
        results[limit] = row
    return results


def collect(repositories, root):
    archives = root / "archives"
    archives.mkdir()
    observations = {}
    for (version, commit), repository in zip(RELEASES.items(), repositories, strict=True):
        work = root / version
        headers, library = build(repository, commit, work, archives)
        executable = probe(work, headers, library, "c")
        modes = ["default", "global", "routed"]
        controls = {}
        if version in SCOPED_RELEASES:
            modes.append("scoped")
        cases = {mode: run_policy(executable, mode) for mode in modes}
        if "scoped" in cases:
            for arm in ("cpp", "rust"):
                control = probe(work, headers, library, arm)
                measure = run_policy(control, "scoped")
                if measure != cases["scoped"]:
                    raise ValueError("wrapping the official options must produce identical observations", arm, version)
                controls[arm] = {"checked": len(measure), "matches_c_observations": True}
        observations[version] = dict(commit=commit, archive_sha256=library.stem, cases=cases, controls=controls)
    return dict(target=f"{system()} {machine()}", releases=observations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("v118", type=Path)
    parser.add_argument("v119", type=Path)
    parser.add_argument("v120", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-libdeflate-allocator-") as directory:
        repositories = tuple(path.resolve() for path in (args.v118, args.v119, args.v120))
        result = collect(repositories, Path(directory).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
