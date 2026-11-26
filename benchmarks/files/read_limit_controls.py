"""Check equivalent lazy path limits in ordinary Rust and C++."""
import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

RUST = r'''
use std::{ffi::OsStr, fs::File, io::Read};

#[derive(Clone, Copy)]
struct ReadPath<'a> { name: &'a OsStr, max: u64 }

fn length(path: ReadPath<'_>) -> i32 {
    let Ok(file) = File::open(path.name) else { return 74 };
    let Ok(info) = file.metadata() else { return 74 };
    if !info.is_file() { return 74; }
    if info.len() > path.max { return 65; }
    let mut data = Vec::new();
    if file.take(path.max + 1).read_to_end(&mut data).is_err() { return 74; }
    if data.len() as u64 > path.max { 65 } else { data.len() as i32 }
}

fn select<'a>(a: ReadPath<'a>, b: ReadPath<'a>, first: bool) -> ReadPath<'a> {
    if first { a } else { b }
}

fn main() {
    let args: Vec<_> = std::env::args_os().collect();
    if args.len() != 4 || (args[3] != "true" && args[3] != "false") { std::process::exit(64); }
    let a = ReadPath { name: &args[1], max: 1 };
    let b = ReadPath { name: &args[2], max: 8 * 1024 * 1024 };
    if cfg!(preflight) {
        let Ok(info) = std::fs::metadata(a.name) else { std::process::exit(74); };
        if info.len() > a.max { std::process::exit(65); }
    }
    std::process::exit(length(select(a, b, args[3] == "true")));
}
'''

CPP = r'''
#include <algorithm>
#include <array>
#include <cstddef>
#include <filesystem>
#include <fstream>
#include <string_view>

struct ReadPath { const char *name; std::size_t max; };

int length(ReadPath path) {
    std::error_code error;
    auto bytes = std::filesystem::file_size(path.name, error);
    if (error || !std::filesystem::is_regular_file(path.name, error) || error) return 74;
    if (bytes > path.max) return 65;
    std::ifstream source(path.name, std::ios::binary);
    if (!source) return 74;
    std::array<char, 4096> buffer;
    std::size_t total = 0;
    do {
        auto count = std::min(buffer.size(), path.max - total + 1);
        source.read(buffer.data(), static_cast<std::streamsize>(count));
        if (source.bad() || (source.fail() && !source.eof())) return 74;
        total += static_cast<std::size_t>(source.gcount());
        if (total > path.max) return 65;
    } while (!source.eof());
    return static_cast<int>(total);
}

ReadPath select(ReadPath a, ReadPath b, bool first) { return first ? a : b; }

int main(int argc, char **argv) {
    if (argc != 4) return 64;
    std::string_view flag = argv[3];
    if (flag != "true" && flag != "false") return 64;
    ReadPath a{argv[1], 1}, b{argv[2], 8 * 1024 * 1024};
#if PREFLIGHT
    std::error_code error;
    auto size = std::filesystem::file_size(a.name, error);
    if (error) return 74;
    if (size > a.max) return 65;
#endif
    return length(select(a, b, flag == "true"));
}
'''

CASES = (
    ("exact_limit", b"A", True, False, 1),
    ("oversize", b"AB", True, False, 65),
    ("absent_selected", None, True, False, 74),
    ("oversize_unused", b"AB", False, False, 3),
    ("absent_unused", None, False, False, 3),
    ("same_file_other_role", b"AB", False, True, 2),
)


def calibration(root):
    results = []
    for arm, suffix, compiler, source in (
        ("rust","rs",["rustc","-O"],RUST),
        ("cpp","cpp",["clang++","-O3","-std=c++17"],CPP),
    ):
        text = root / f"control.{suffix}"
        text.write_text(source)
        for preflight in (False,True):
            binary = root/f"{arm}-{preflight}"
            selected = (["--cfg","preflight"] if arm=="rust" else ["-DPREFLIGHT=1"]) if preflight else []
            subprocess.run([*compiler,*selected,text,"-o",binary],check=True,timeout=25)
            observed = []
            for name,payload,first,alias,expected in CASES:
                a,b = root/"a",root/"b"
                a.unlink(missing_ok=True)
                if payload is not None:
                    a.write_bytes(payload)
                b.write_bytes(b"XYZ")
                run = subprocess.run([binary,a,a if alias else b,str(first).lower()],
                                     capture_output=True,timeout=4)
                observed.append(dict(case=name,expected=expected,actual=run.returncode,passed=run.returncode==expected))
            failures = [item["case"] for item in observed if not item["passed"]]
            if failures != (["oversize_unused","absent_unused","same_file_other_role"] if preflight else []):
                raise ValueError((arm,preflight,failures))
            results.append(dict(arm=arm,preflight=preflight,results=observed))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    with TemporaryDirectory() as temp:
        print(json.dumps(calibration(Path(temp)),indent=2))


if __name__=="__main__":
    main()
