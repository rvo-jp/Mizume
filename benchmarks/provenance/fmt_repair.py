"""Find native changes from labelled output examples and a fixed, local repair space."""
import argparse
from dataclasses import dataclass
from itertools import product
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
from xml.etree import ElementTree

STRING = r'"(?:[^"\\]|\\.)*"'
EXAMPLE = re.compile(r'fmt::print\(('+STRING+r'),\s*(-?\d+)\);\s*//\s*expected:\s*('+STRING+
                     r'),\s*actual:\s*('+STRING+r')')
ASSERTION = re.compile(r'EXPECT_EQ\(\s*('+STRING+r'),\s*fmt::format\(\s*('+STRING+
                       r'),\s*(-?(?:0|[1-9]\d*))\s*\)\s*\)')
# Protocol: kind, signed integer, ASCII single-line format. Output bytes are hex;
# a format error has its own tag and cannot satisfy an expected string.
DRIVER = r'''
#include <fmt/format.h>
#include <iostream>
#include <locale>
#include <string>
struct Grouping : std::numpunct<char> {
  char do_thousands_sep() const override { return '_'; }
  std::string do_grouping() const override { return "\3"; }
};
template <typename T> std::string render(const std::string& spec, T value, bool grouped) {
  static const std::locale locale(std::locale::classic(), new Grouping);
  if (grouped) return fmt::vformat(locale, spec, fmt::make_format_args(value));
  return fmt::vformat(spec, fmt::make_format_args(value));
}
int main() {
  std::string line;
  while (std::getline(std::cin, line)) {
    auto a = line.find('\t'), b = line.find('\t', a + 1);
    int n = std::stoi(line.substr(a + 1, b - a - 1));
    std::string spec = line.substr(b + 1), out;
    try {
      switch (line[0]) {
      case 'I': case 'i': out = render(spec, n, line[0] == 'I'); break;
      case 'f': out = render(spec, double(n) + 0.5, false); break;
      case 's': out = render(spec, std::string("abc"), false); break;
      case 'c': out = render(spec, 'A', false); break;
      default: return 2;
      }
      const char digits[] = "0123456789abcdef";
      std::cout << '=';
      for (unsigned char c : out) std::cout << digits[c >> 4] << digits[c & 15];
      std::cout << '\n';
    } catch (const fmt::format_error&) { std::cout << "!\n"; }
  }
}
'''


def tag(s):
    return "=" + s.encode().hex()


def examples(request):
    result = []
    for spec, value, expected, actual in EXAMPLE.findall(request):
        fmt, want, got = map(json.loads, (spec, expected, actual))
        if fmt.endswith("\n") and not want.endswith("\n") and not got.endswith("\n"):
            fmt = fmt[:-1]
        result.append((("i", int(value), fmt), tag(want), tag(got)))
    # Side-by-side standard and library calls with a shared literal-valued variable
    # and the two displayed outputs. Use the reference only when the request names it.
    pair = re.search(r'std::format\(('+STRING+r"),\s*(\w+)\)\s*<<\s*' '\s*<<\s*"
                     r'fmt::format\(\1,\s*\2\)', request)
    displays = re.search(r'yields:\s*```([^\s`]+) ([^\s`]+)```', request)
    if pair and displays:
        definition = re.search(r'\bconst auto\s+'+re.escape(pair[2])+r'\s*=\s*(-?\d+)\s*;', request)
        if definition:
            result.append((("i", int(definition[1]), json.loads(pair[1])), tag(displays[1]), tag(displays[2])))
    return result


def safe_format(fmt):
    return (fmt.isascii() and fmt.isprintable() and len(fmt) <= 80
            and all(int(n) <= 256 for n in re.findall(r'\d+', fmt)))


def old_examples(files):
    cases = {}
    for path, data in files.items():
        if not path.startswith("test/") or not path.endswith((".cc", ".h")):
            continue
        for expected, spec, val in ASSERTION.findall(data.decode(errors="replace")):
            try:
                want, fmt = map(json.loads, (expected, spec))
            except ValueError:  # C++ literals beyond the supported escape subset.
                continue
            if safe_format(fmt) and -(2**31) <= int(val) < 2**31:
                key = ("i", int(val), fmt)
                if key in cases and cases[key] != tag(want):
                    raise ValueError("different expected results for the same call")
                cases[key] = tag(want)
    return cases


def run(exe, cases, profile=None):
    payload = "".join(f"{kind}\t{n}\t{spec}\n" for kind, n, spec in cases)
    env = os.environ.copy()
    if profile:
        env["LLVM_PROFILE_FILE"] = str(profile)
    result = subprocess.run([exe], input=payload, text=True, capture_output=True, check=True, env=env)
    rows = result.stdout.splitlines()
    if len(rows) != len(cases):
        raise ValueError("missing native results")
    return rows


def build(work, profiled=False, standard=False):
    exe = work / ("libcxx" if standard else "profiled" if profiled else "ordinary")
    flags = ["-fprofile-instr-generate", "-fcoverage-mapping"] if profiled else []
    source = "standard.cc" if standard else "driver.cc"
    cmd = ["clang++", "-std=c++20" if standard else "-std=c++17", "-O0",
           "-DFMT_HEADER_ONLY", "-Iinclude", *flags, source, "-o", exe]
    result = subprocess.run(cmd, cwd=work, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr)
    return exe


def tool(name):
    return subprocess.check_output(["xcrun", "--find", name], text=True).strip()


def active_bodies(exe, case, work):
    raw, merged = work / "one.profraw", work / "one.profdata"
    if raw.exists():
        raw.unlink()
    run(exe, [case], raw)
    subprocess.run([tool("llvm-profdata"), "merge", "-sparse", raw, "-o", merged], check=True)
    exported = json.loads(subprocess.check_output([tool("llvm-cov"), "export", exe,
                                                  "-instr-profile", merged]))
    active = set()
    for fn in exported["data"][0]["functions"]:
        if not fn["count"]:
            continue
        region = fn["regions"][0]
        source = Path(fn["filenames"][region[5]])
        if source.is_relative_to(work / "include"):
            active.add((str(source.relative_to(work)), *region[:4]))
    return active


@dataclass(frozen=True)
class Edit:
    file: str
    start: int
    end: int
    replacement: bytes
    line: int
    guard: str


def candidates(work, sites):
    for path, a, b, c, d in sorted(sites):
        lines = (work / path).read_bytes().splitlines(keepends=True)
        before = sum(map(len, lines[:a-1])) + b-1
        after = sum(map(len, lines[:c-1])) + d-1
        data = b"".join(lines)
        body = data[before:after]
        # Only short void functions, with a full compound body and no parameters.
        if not re.search(rb"\bvoid\s+\w+\(\)\s*$", data[max(before-120,0):before]):
            continue
        if not body.startswith(b"{") or not body.endswith(b"}") or c-a > 16:
            continue
        yield Edit(path, before, after, b"{}", a, "skip body")
        # Lift a simple existing comparison to entry; never reevaluate a call or assignment.
        predicates = re.findall(rb"\bif\s*\(\s*([\w.:]+\s*(?:==|!=)\s*[\w.:]+)\s*\)", body)
        for pred in sorted(set(predicates)):
            for condition in [pred, b"!(" + pred + b")"]:
                modified = b"{ if (" + condition + b") return;" + body[1:]
                yield Edit(path, before, after, modified, a, condition.decode())


def matrix():
    # Cross independent public formatting dimensions, including invalid type/spec pairs.
    for align, fill, sign, alternate, zero, width, typ in product(
            ("", "<", ">", "^"), ("", "*", "0"), ("", "+"), ("", "#"), ("", "0"),
            ("", "6", "10"), ("", "d", "x", "f", "s")):
        if fill and not align:
            continue
        spec = "{:" + fill + align + sign + alternate + zero + width + typ + "}"
        for kind, n in [("i",-42), ("i",0), ("i",19), ("f",-3), ("c",65), ("s",0)]:
            yield kind, n, spec
    for kind, n, width, flag, locale, typ in product(
            ("i", "I"), (-12345, 123456789), ("", "10", "<010"), ("", "#"), ("", "L"),
            ("", "d", "x", "X", "b", "o")):
        prefix = "<" + flag + "010" if width == "<010" else flag + width
        yield kind, n, "{:" + prefix + locale + typ + "}"


def grade_suite(archive, revision, work, edit, test_patch):
    project = work / "suite"
    build_dir = work / "build"
    with tarfile.open(archive) as tar:
        for member in tar:
            name = Path(member.name).relative_to("fmt-" + revision)
            if ".." in name.parts:
                raise ValueError("invalid archive path")
            if member.isfile():
                dest = project / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(tar.extractfile(member).read())
    source = project / edit.file
    original = source.read_bytes()
    source.write_bytes(original[:edit.start] + edit.replacement + original[edit.end:])
    subprocess.run(["git", "apply", "--include=test/format-test.cc", "-"], cwd=project,
                   input=test_patch, text=True, check=True)
    commands = [
        ["cmake", "-S", project, "-B", build_dir, "-DFMT_DOC=OFF", "-DFMT_TEST=ON",
         "-DCMAKE_POLICY_VERSION_MINIMUM=3.5", "-DCMAKE_CXX_STANDARD=17"],
        ["cmake", "--build", build_dir, "--target", "format-test", "-j4"],
        [build_dir / "bin/format-test", "--gtest_output=xml:" + str(work / "tests.xml")],
    ]
    for command in commands:
        result = subprocess.run(command, cwd=project, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stdout[-3000:] + result.stderr[-3000:])
    tests = ElementTree.parse(work / "tests.xml").getroot()
    return {key: int(tests.attrib[key]) for key in ("tests", "failures", "disabled", "errors")}


def setter_assembly(work):
    """Grading-only comparison of the actually changed formatter on the two character widths."""
    source = '#include <fmt/core.h>\n' + "\n".join(
        f'extern "C" void {name}(fmt::basic_format_specs<{typ}>& s) '
        f'{{ fmt::detail::specs_setter<{typ}>(s).on_zero(); }}'
        for name, typ in (("narrow", "char"), ("wide", "wchar_t")))
    return subprocess.run(["clang++", "-std=c++17", "-Iinclude", "-O2", "-x", "c++", "-", "-S", "-o", "-"],
                          input=source, cwd=work, capture_output=True, text=True, check=True).stdout


def read_base(root, rev, work):
    files = {}
    with tarfile.open(root / (rev + ".tar.gz")) as tar:
        for member in tar:
            top, _, name = member.name.partition("/")
            if top != "fmt-" + rev:
                raise ValueError("unexpected archive")
            if ".." in Path(name).parts:
                raise ValueError("invalid archive path")
            if member.isfile() and name.startswith(("include/", "test/")) and name.endswith((".cc", ".h")):
                files[name] = tar.extractfile(member).read()
                if name.startswith("include/"):
                    path = work / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(files[name])
    return files


def discover(training, files, work, probes):
    (work / "driver.cc").write_text(DRIVER)
    old = build(work)
    failing = [case for case, _, _ in training]
    if any(not safe_format(fmt) or not -(2**31) <= value < 2**31 for _, value, fmt in failing):
        raise ValueError("unsupported input format")
    if not training or run(old, failing) != [actual for _, _, actual in training]:
        raise ValueError("examples must reproduce reported output")
    legacy = old_examples(files)
    if run(old, list(legacy)) != list(legacy.values()):
        raise ValueError("old tests disagree with fixture")

    reductions = []
    for (kind, value, spec), expected, _ in training:
        neighbors = sorted({(kind, value, spec[:i]+spec[i+1:]) for i in range(len(spec))})
        good = [case for case, got in zip(neighbors, run(old, neighbors), strict=True) if got == expected]
        if len(good) != 1:
            raise ValueError("unique successful neighbor required for this screen")
        reductions.append(good[0])

    profiled = build(work, True)
    bad_sites = set.intersection(*(active_bodies(profiled, case, work) for case in failing))
    good_sites = set.union(*(active_bodies(profiled, case, work) for case in reductions))
    edit_sites = bad_sites - good_sites
    baseline = run(old, probes)
    dropped = {spec[i] for (_, _, spec), neighbor in zip(failing, reductions, strict=True)
               for i in range(len(spec)) if spec[:i] + spec[i+1:] == neighbor[2]}
    if len(dropped) != 1:
        raise ValueError("no shared deletion")
    symbol, = dropped
    simplified = run(old, [(k, n, s.replace(symbol, "", 1)) for k, n, s in probes])
    proposals = []
    chosen = []
    expected = [want for _, want, _ in training]
    for edit in candidates(work, edit_sites):
        path = work / edit.file
        original = files[edit.file]
        path.write_bytes(original[:edit.start] + edit.replacement + original[edit.end:])
        try:
            binary = build(work)
            reported = run(binary, failing) == expected
            regressions = [case for case, output in zip(legacy, run(binary, list(legacy)), strict=True)
                           if output != legacy[case]]
            if reported and not regressions:
                chosen.append(edit)
            outputs = run(binary, probes)
            proposals.append((dict(path=edit.file, line=edit.line, guard=edit.guard,
                                   matches_request=reported, failed_old_cases=regressions), outputs))
        finally:
            path.write_bytes(original)

    evidence = dict(reduced=[case[2] for case in reductions], deleted_character=symbol,
                    preserved_tests=len(legacy), shared_failing_bodies=len(bad_sites),
                    differential_bodies=len(edit_sites))
    return evidence, baseline, simplified, proposals, chosen


def measure(task, root, work):
    rev = task["base_commit"]
    training = examples(task["problem_statement"])
    files = read_base(root, rev, work)
    probes = sorted(set(matrix()))
    evidence, baseline, simplified, proposals, chosen = discover(training, files, work, probes)
    failing = [case for case, _, _ in training]
    expected = [want for _, want, _ in training]
    # The official change and new tests are consulted only after candidate construction and selection.
    check_setter = task["instance_id"] == "fmtlib__fmt-3248"
    old_asm = setter_assembly(work) if check_setter else None
    patch = task["patch"]
    subprocess.run(["git", "apply", "--whitespace=nowarn", "--include=include/**", "-"], cwd=work,
                   input=patch, text=True, check=True)
    if all((work / name).read_bytes() == data for name, data in files.items() if name.startswith("include/")):
        raise ValueError("grading reference was not applied")
    reference = build(work)
    reference_asm = setter_assembly(work) if check_setter else None
    gold = run(reference, probes)
    if run(reference, failing) != expected:
        raise ValueError("grading revision does not reproduce the requested behavior")
    changed = [(case, actual, want) for case, actual, want in zip(probes, simplified, gold, strict=True)
               if actual != want]
    witness = min(changed, key=lambda r: (len(r[0][2]), abs(r[0][1]), r[0])) if changed else None
    added_tests = old_examples({"test/added.cc":"\n".join(s[1:] for s in task["test_patch"].splitlines()
                                                          if s.startswith("+") and not s.startswith("+++")).encode()})
    std_driver = DRIVER.replace("#include <fmt/format.h>", "#include <format>").replace("fmt::", "std::")
    (work / "standard.cc").write_text(std_driver)
    std_binary = build(work, standard=True)
    standard = run(std_binary, probes)
    standard_request = run(std_binary, failing) == expected
    report = []
    for result, outputs in proposals:
        result["reference_mismatches"] = sum(x != y for x, y in zip(outputs, gold, strict=True))
        result["libcxx_mismatches"] = sum(x != y for x, y in zip(outputs, standard, strict=True))
        report.append(result)
    validation = []
    if run(reference, list(added_tests)) != list(added_tests.values()):
        raise ValueError("reference disagrees with official added tests")
    for edit in chosen:
        # Grade only frozen winners on the newly added tests. Rebuild from the old tree.
        for name, data in files.items():
            if name.startswith("include/"):
                (work / name).write_bytes(data)
        original = files[edit.file]
        (work / edit.file).write_bytes(original[:edit.start] + edit.replacement + original[edit.end:])
        results = run(build(work), list(added_tests))
        suite = grade_suite(root / (rev + ".tar.gz"), rev, work, edit, task["test_patch"])
        entry = dict(path=edit.file, line=edit.line, guard=edit.guard, format_suite=suite,
                     added_tests_passed=sum(x == y for x, y in zip(results, added_tests.values(), strict=True)))
        if check_setter:
            assembly = setter_assembly(work)
            entry.update(setter_assembly_matches_reference=assembly == reference_asm,
                         setter_assembly_changed=assembly != old_asm)
        validation.append(entry)
    return dict(base=rev, **evidence,
                unconditional_delete_mismatches=len(changed), unconditional_delete_witness=witness,
                changed_by_reference=sum(x != y for x, y in zip(baseline, gold, strict=True)),
                reference_vs_libcxx=sum(x != y for x, y in zip(gold, standard, strict=True)),
                native_matrix=len(probes), candidates=report, standard_matches_request=standard_request,
                supported_added_assertions=len(added_tests), selected=validation)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    args = cli.parse_args()
    dataset = json.loads((args.root / "fmt-tasks.json").read_text())
    rows = dataset["rows"]
    if dataset["partial"] or len(rows) != dataset["num_rows_total"] or len(rows) != 11:
        raise ValueError("incomplete discovery cohort")
    counts = {}
    studies = {}
    for row in rows:
        task = row["row"]
        name = task["instance_id"]
        counts[name] = len(examples(task["problem_statement"]))
        if counts[name]:
            with tempfile.TemporaryDirectory() as tmp:
                studies[name] = measure(task, args.root, Path(tmp).resolve())
    print(json.dumps(dict(examples=counts, studies=studies), indent=2, sort_keys=True))
