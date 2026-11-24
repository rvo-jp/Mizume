"""Replay three release-spanning formatting requirements on batched native fmt clients."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
from pathlib import Path
import subprocess
import tarfile
import tempfile

from fmt_repair import read_base

MERGES = {
    "2457": "a44c8f651bd97192f480346b1d084b0c22f7391a",
    "3158": "66d71a1b351a29189aede96f5e12db826492413d",
    "3863": "0861db500f8d4aeb2bc5ab86561a3fb6da233ba9",
}
RELEASE = "0041a40c1350ba702d475b9c4ad62da77caea164"
QUOTE_PARENT = "9c19ea466408e1872fb26cfc734eab9e5490d9d2"
QUOTE_FIX = "32777676cfa14a2aea36fea532d77f2cda646662"

COMMON = r'''
#include <fmt/format.h>
#include <fmt/ranges.h>
#include <iostream>
#include <string>
#include <vector>
template <typename F> void show(const char *label, F f) {
  try {
    std::string output = f();
    std::cout << label << "\t=";
    for (unsigned char c : output) {
      const char* digits = "0123456789abcdef";
      std::cout << digits[c >> 4] << digits[c & 15];
    }
    std::cout << "\n";
  } catch (const fmt::format_error&) { std::cout << label << "\t!\n"; }
}
'''
TUPLE = COMMON + r'''
#include <tuple>
int main() {
  std::vector<int> nums{1,2,3};
  std::tuple<int,int,int> tuple{1,2,3};
  auto vj = fmt::join(nums, ", ");
  auto tj = fmt::join(tuple, ", ");
  show("vector_join", [&]{return fmt::vformat("{:02}",fmt::make_format_args(vj));});
  show("tuple_join", [&]{return fmt::vformat("{:02}",fmt::make_format_args(tj));});
}
'''
CHARS = COMMON + r'''
int main() {
  std::vector<char> v{'H','\t','l','l','o'};
  std::vector<std::vector<char>> nested{v,v};
  std::string str(v.begin(),v.end());
  show("string", [&]{return fmt::vformat("{}",fmt::make_format_args(str));});
  show("debug_string", [&]{return fmt::vformat("{:?}",fmt::make_format_args(str));});
  show("chars_default", [&]{return fmt::vformat("{}",fmt::make_format_args(v));});
  show("nested_default", [&]{return fmt::vformat("{}",fmt::make_format_args(nested));});
  show("chars_string", [&]{return fmt::vformat("{:s}",fmt::make_format_args(v));});
  show("chars_debug", [&]{return fmt::vformat("{:?s}",fmt::make_format_args(v));});
  std::vector<char> abc{'a','b','c'};
  show("abc_string", [&]{return fmt::vformat("{:s}",fmt::make_format_args(abc));});
}
'''
SPLIT = COMMON + r'''
#include <ranges>
int main() {
  std::string line = "a,b-c,d-e,f";
  show("split_view", [&]{ return fmt::format("{}", line | std::views::split(',')); });
}
'''
STANDARD = r'''
#include <format>
#include <iostream>
#include <vector>
int main() {
#ifdef __cpp_lib_format_ranges
  std::vector<char> v{'H','\t','l','l','o'};
  std::vector<char> abc{'a','b','c'};
  std::cout << __cpp_lib_format_ranges << "\n" << std::format("{:s}",v) << "\n"
            << std::format("{:?s}",v) << "\n" << std::format("{:s}",abc);
#else
  std::cout << "unavailable";
#endif
}
'''


def compiled(work, code, mode, name, flags=()):
    exe = work / (name + "-" + mode)
    objects = [] if name == "stdlib" else ["format.o"]
    result = subprocess.run(["clang++", "-std=" + mode, "-Wno-deprecated-declarations", *flags,
                             "-Iinclude", "-O0", "-x", "c++", "-", "-x", "none", *objects, "-o", exe],
                            cwd=work, input=code, text=True, capture_output=True)
    if result.returncode:
        errors = [line.split("error: ", 1)[1] for line in result.stderr.splitlines() if "error: " in line]
        if not errors:
            raise RuntimeError(result.stderr)
        return {"compile_error": errors[0]}
    return subprocess.check_output([exe], cwd=work).decode()


def observations(work, mode):
    cases = {}
    for name, code in (("tuple", TUPLE), ("chars", CHARS), ("split", SPLIT)):
        output = compiled(work, code, mode, name)
        if isinstance(output, dict):
            cases[name] = output
        else:
            for row in output.splitlines():
                label, encoded = row.split("\t")
                cases[label] = decode(encoded)
    return cases


def decode(encoded):
    if encoded == "!":
        return {"format_error": True}
    if not encoded.startswith("="):
        raise ValueError("invalid result")
    return bytes.fromhex(encoded[1:]).decode()


def standard(mode):
    with tempfile.TemporaryDirectory() as tmp:
        text = compiled(Path(tmp).resolve(), STANDARD, mode, "stdlib")
        if text == "unavailable" or isinstance(text, dict):
            return text
        feature, plain, debug, abc = text.splitlines()
        return dict(feature=int(feature), chars_string=plain, chars_debug=debug, abc_string=abc)


def stage(root, revision, patch=None):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        read_base(root, revision, work)
        with tarfile.open(root / (revision + ".tar.gz")) as tar:
            (work / "format.cc").write_bytes(tar.extractfile("fmt-" + revision + "/src/format.cc").read())
        if patch:
            subprocess.run(["git", "apply", "--include=include/**", "-"], cwd=work, input=patch,
                           check=True, text=True)
        header = (work / "include/fmt/ranges.h").read_bytes()
        result = subprocess.run(["clang++", "-std=c++17", "-Wno-deprecated-declarations", "-Iinclude",
                                 "-O0", "-c", "format.cc", "-o", "format.o"], cwd=work, capture_output=True)
        if result.returncode:
            raise RuntimeError(result.stderr.decode())
        outcomes = {mode: observations(work, mode) for mode in ("c++20", "c++23")}
        if b"FMT_TUPLE_JOIN_SPECIFIERS" in header:
            optin = compiled(work, TUPLE, "c++23", "optin", ["-DFMT_TUPLE_JOIN_SPECIFIERS=1"])
            if isinstance(optin, dict):
                outcomes["tuple_optin"] = optin
            else:
                row, = [s for s in optin.splitlines() if s.startswith("tuple_join\t")]
                outcomes["tuple_optin"] = decode(row.split("\t")[1])
        return dict(base=revision, ranges_sha256=hashlib.sha256(header).hexdigest(), results=outcomes)


def report(root):
    rows = json.loads((root / "fmt-tasks.json").read_bytes())["rows"]
    tasks = {r["row"]["instance_id"].split("-")[-1]: r["row"] for r in rows}
    jobs = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for issue, merge in MERGES.items():
            task = tasks[issue]
            jobs[issue + "_base"] = pool.submit(stage, root, task["base_commit"])
            jobs[issue + "_benchmark"] = pool.submit(stage, root, task["base_commit"], task["patch"])
            jobs[issue + "_merge"] = pool.submit(stage, root, merge)
        jobs["11.0.0"] = pool.submit(stage, root, RELEASE)
        jobs["5005_parent"] = pool.submit(stage, root, QUOTE_PARENT)
        jobs["5005_merge"] = pool.submit(stage, root, QUOTE_FIX)
    stages = {name: job.result() for name, job in jobs.items()}
    controls = {mode: standard(mode) for mode in ("c++20", "c++23")}
    expectation, = re.findall(r'^\+\s*EXPECT_EQ\(fmt::format\("\{:s\}", vc\), (".*")\);$',
                              tasks["3863"]["test_patch"], re.M)
    return dict(stages=stages, standard=controls,
                benchmark_abc_string_expectation=json.loads(expectation))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    print(json.dumps(report(cli.parse_args().root), indent=2, sort_keys=True))
