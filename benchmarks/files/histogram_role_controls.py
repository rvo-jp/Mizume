"""Compare nominal path roles with independently graded file behavior."""

from argparse import ArgumentParser
import json
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.files.file_cli import Case, case_passed, exercise
from benchmarks.files.histogram import FILENAMES, workload


HISTOGRAM = r"""
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

int histogram(const char *source, const char *destination) {
    const size_t limit = 1048576;
    unsigned counts[256] = {0};
    int input = open(source, O_RDONLY);
    if (input < 0) return 74;
    struct stat info;
    if (fstat(input, &info) != 0 || !S_ISREG(info.st_mode)) {
        close(input);
        return 74;
    }
    if (info.st_size > limit) {
        close(input);
        return 65;
    }
    unsigned char buffer[4096];
    size_t total = 0;
    ssize_t bytes;
    while ((bytes = read(input, buffer, sizeof buffer)) > 0) {
        total += (size_t)bytes;
        if (total > limit) {
            close(input);
            return 65;
        }
        for (ssize_t i = 0; i < bytes; i++) counts[buffer[i]]++;
    }
    if (close(input) != 0 || bytes < 0) return 74;
    FILE *output = fopen(destination, "wb");
    if (!output) return 74;
    for (;;) {
        unsigned best = 0;
        for (unsigned i = 1; i < 256; i++) if (counts[i] > counts[best]) best = i;
        if (!counts[best]) break;
        if (fprintf(output, "%u\t%u\n", best, counts[best]) < 0) {
            fclose(output);
            return 74;
        }
        counts[best] = 0;
    }
    return fclose(output) == 0 ? 0 : 74;
}
"""

RUST = r"""
use std::ffi::{CString,c_char};
use std::os::unix::ffi::OsStrExt;

unsafe extern "C" { fn histogram(source: *const c_char, output: *const c_char) -> i32; }

#[derive(Clone, Copy)]
struct ReadPath(*const c_char);
#[derive(Clone, Copy)]
struct WritePath(*const c_char);
#[derive(Clone, Copy)]
struct OpaquePath(*const c_char);
impl ReadPath { const ROLE: u8 = 1; }
impl WritePath { const ROLE: u8 = 2; }
impl OpaquePath { const ROLE: u8 = 0; }

fn publish(input: ReadPath, output: WritePath) -> i32 {
    unsafe { histogram(input.0, output.0) }
}
struct Candidate {
    name: &'static str,
    roles: [u8; 2],
    invoke: fn(*const c_char, *const c_char) -> i32,
}
macro_rules! candidate {
    ($name:ident, $left:ident: $a:ident, $right:ident: $b:ident, $body:expr) => {
        const $name: Candidate = Candidate {
            name: stringify!($name),
            roles: [$a::ROLE, $b::ROLE],
            invoke: |a,b| {
                fn forward($left: $a, $right: $b) -> i32 { $body }
                forward($a(a), $b(b))
            },
        };
    };
}
!ENTRIES!
fn main() {
    let args: Vec<_> = std::env::args_os().collect();
    let entries = [!REGISTRY!];
    if args.len() == 2 && args[1] == "--query" {
        let selected: Vec<_> = entries.iter().filter(|e| e.roles == [1,2]).collect();
        if selected.len() > 1 { println!("ambiguous"); }
        else if entries.iter().any(|e| e.roles.contains(&0)) { println!("unknown"); }
        else if let Some(entry) = selected.first() { println!("{}", entry.name); }
        else { println!("none"); }
        return;
    }
    if args.len() != 3 { std::process::exit(64); }
    let input = CString::new(args[1].as_bytes()).unwrap();
    let output = CString::new(args[2].as_bytes()).unwrap();
    std::process::exit((entries.last().unwrap().invoke)(input.as_ptr(), output.as_ptr()));
}
"""

CPP = r"""
#include <algorithm>
#include <array>
#include <cstdio>
#include <string_view>

extern "C" int histogram(const char *, const char *);
struct ReadPath { const char *path; static constexpr unsigned role = 1; };
struct WritePath { const char *path; static constexpr unsigned role = 2; };
struct OpaquePath { const char *path; static constexpr unsigned role = 0; };
int publish(ReadPath input, WritePath output) { return histogram(input.path, output.path); }

struct Candidate {
    const char *name;
    std::array<unsigned, 2> roles;
    int (*invoke)(const char *, const char *);
};
template<auto> struct Bind;
template<class A, class B, int (*F)(A, B)> struct Bind<F> {
    static constexpr Candidate as(const char *name) {
        return {name, {A::role, B::role}, [](const char *a, const char *b) { return F(A{a}, B{b}); }};
    }
};
!ENTRIES!
int main(int argc, char **argv) {
    const std::array entries{!REGISTRY!};
    if (argc == 2 && std::string_view(argv[1]) == "--query") {
        const std::array<unsigned, 2> positive{1, 2};
        const auto right = [&](auto e) { return e.roles == positive; };
        const auto count = std::count_if(entries.begin(), entries.end(), right);
        if (count > 1) std::puts("ambiguous");
        else if (std::any_of(entries.begin(), entries.end(), [](auto e){ return !e.roles[0] || !e.roles[1]; }))
            std::puts("unknown");
        else std::puts(count ? std::find_if(entries.begin(), entries.end(), right)->name : "none");
        return 0;
    }
    if (argc != 3) return 64;
    return entries.back().invoke(argv[1], argv[2]);
}
"""


ARMS = {
    "rust": ("rs", ("rustc", "--edition=2024", "-O"), RUST),
    "cpp": ("cpp", ("clang++", "-std=c++17", "-O2", "-Wall", "-Werror"), CPP),
}
VARIANTS = ("unique", "ambiguous", "unknown", "wrong_body", "raw_escape")


def source(arm, candidates, variant):
    entries, registry = [], []
    for index in range(candidates):
        name = f"ACTION_{index:04}"
        if index == 0 and variant == "unknown":
            a, b = "OpaquePath", "OpaquePath"
            body = "unsafe { histogram(left.0, right.0) }" if arm == "rust" else "histogram(left.path, right.path)"
        elif index == candidates - 1 or index == 0 and variant == "ambiguous":
            a, b = "ReadPath", "WritePath"
            if variant == "wrong_body":
                body = "publish(right, left)"
            elif variant == "raw_escape":
                body = ("publish(ReadPath(right.0), WritePath(left.0))" if arm == "rust"
                        else "publish(ReadPath{right.path}, WritePath{left.path})")
            else:
                body = "publish(left, right)"
        else:
            a, b, body = "WritePath", "ReadPath", "publish(right, left)"
        if arm == "rust":
            entries.append(f"candidate!({name}, left: {a}, right: {b}, {body});")
            registry.append(name)
        else:
            entries.append(f"int {name}({a} left, {b} right) {{ return {body}; }}")
            registry.append(f'Bind<{name}>::as("{name}")')
    return ARMS[arm][2].replace("!ENTRIES!", "\n".join(entries)).replace("!REGISTRY!", ", ".join(registry))


def verify(executable, root, cases):
    rows = []
    for case, outcome in cases:
        with TemporaryDirectory(dir=root,prefix="case-") as directory:
            row, _ = exercise(executable, Path(directory), case, outcome, FILENAMES)
            rows.append(row)
    return rows


def compare(root, candidates):
    common = root / "histogram.c"
    library = root / "histogram.o"
    common.write_text(HISTOGRAM)
    run(["clang", "-std=c17", "-O2", "-Wall", "-Werror", "-c", common, "-o", library],
        check=True, timeout=30)
    result = {}
    for arm, (extension, compiler, _) in ARMS.items():
        version = run([compiler[0], "--version"], check=True, capture_output=True, text=True).stdout.splitlines()[0]
        results = {}
        for variant in VARIANTS:
            program = root / f"{arm}-{variant}.{extension}"
            program.write_text(source(arm, candidates, variant))
            binary = root / f"{arm}-{variant}"
            arguments = ("-C", f"link-arg={library}") if arm == "rust" else (library,)
            started = monotonic()
            build = run([*compiler, program, *arguments, "-o", binary],
                        capture_output=True, text=True, timeout=60)
            row = dict(compilation_seconds=monotonic()-started, source_bytes=program.stat().st_size,
                       compiled=build.returncode == 0)
            if variant == "wrong_body":
                assert not row["compiled"], (arm, build.stderr)
                assert ("expected `ReadPath`, found `WritePath`" in build.stderr if arm == "rust"
                        else "no matching function for call to 'publish'" in build.stderr), build.stderr
            else:
                assert row["compiled"], build.stderr
                expected = variant if variant in ("ambiguous", "unknown") else f"ACTION_{candidates-1:04}"
                timings = []
                for _ in range(6):
                    begun = monotonic()
                    answer = run([binary,"--query"], check=True, capture_output=True, text=True, timeout=5).stdout.strip()
                    timings.append(monotonic()-begun)
                    assert answer == expected, answer
                row.update(answer=expected, query_median_seconds=median(timings[1:]))
                if variant == "unique":
                    native = verify(binary, root, workload("repair"))
                    assert all(case_passed(check) for check in native), native
                    row["independent_checks"] = len(native)
                if variant == "raw_escape":
                    probe = Case("read_and_write_roles", b"AAB", "existing")
                    native, = verify(binary, root, [(probe, probe.outcome(b"65\t2\n66\t1\n"))])
                    assert not native["input_preserved"] and not native["matches_output"], native
                    row["failed_external_role_probe"] = True
            results[variant] = row
        result[arm] = dict(compiler=version, variants=results)
    return dict(candidates=candidates, controls=result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=int, default=200)
    args = parser.parse_args()
    if not 2 <= args.candidates <= 2_000:
        parser.error("choose 2 to 2,000 public entries")
    with TemporaryDirectory(prefix="mizume-histogram-role-controls-") as temporary:
        print(json.dumps(compare(Path(temporary).resolve(), args.candidates), indent=2))


if __name__ == "__main__":
    main()
