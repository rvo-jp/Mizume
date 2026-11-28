"""Calibrate Git and token-level repair against the approved zlib C boundary."""

from difflib import SequenceMatcher
from hashlib import sha256
from itertools import combinations
import json
import re
import subprocess

from benchmarks.compatibility.zlib.zlib_count_contract import command
from benchmarks.compatibility.zlib.zlib_count_workflow import COUNTS, grade_counts
from benchmarks.native.native_format import library_name
from benchmarks.recovery.history_patch_controls import candidates, initialize


TOKEN = re.compile(rb"[A-Za-z0-9_]+|[^\s]")
MAX_CANDIDATES = 8


class BuildError(ValueError):
    pass


def adapter(arm, symbol, lengths):
    written, consumed = lengths
    if arm == "rust":
        count = "usize" if symbol.endswith("_z") else "std::ffi::c_ulong"
        return f'''
type Count = {count};
unsafe extern "C" {{
    fn {symbol}(out: *mut u8, length: *mut Count, input: *const u8, used: *mut Count) -> i32;
}}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {COUNTS}(mut out: *mut u8, capacity: *mut usize, input: *const u8, total: *mut usize) -> i32 {{
    let mut empty = 0;
    if out.is_null() && unsafe {{ *capacity }} == 0 {{ out = &mut empty; }}
    let mut written = unsafe {{ *capacity }} as Count;
    let mut consumed = unsafe {{ *total }} as Count;
    unsafe {{ let status = {symbol}(out, &mut written, input, &mut consumed); *capacity = {written} as usize; *total = {consumed} as usize; status }}
}}
'''.encode()

    count = "z_size_t" if symbol.endswith("_z") else "uLong"
    return f'''
#include "zlib.h"
#include <cstddef>
#include <cstdint>
extern "C" int32_t {COUNTS}(uint8_t *out, std::size_t *capacity, const uint8_t *input, std::size_t *total) {{
    uint8_t empty = 0;
    if (!out && *capacity == 0) out = &empty;
    {count} written = *capacity, consumed = *total;
    const auto status = {symbol}(out, &written, input, &consumed); *capacity = {written}; *total = {consumed};
    return status;
}}
'''.encode()


def token_repairs(previous, current):
    """Try undoing pairs of exchanged tokens, without knowing their names or offsets."""
    before, after = list(TOKEN.finditer(previous)), list(TOKEN.finditer(current))
    matcher = SequenceMatcher(None, [token[0] for token in before],
                              [token[0] for token in after], autojunk=False)
    replacements = [
        (before[i][0], after[j])
        for tag, i, end_i, j, end_j in matcher.get_opcodes()
        if tag == "replace" and end_i - i == end_j - j == 1
    ]
    for (first, a), (second, b) in combinations(replacements, 2):
        if first == b[0] and second == a[0]:
            yield current[:a.start()] + first + current[a.end():b.start()] + second + current[b.end():]


def build(arm, root, source, release, include, name):
    image = root / library_name(name)
    obj = image.with_suffix(".o")
    try:
        if arm == "rust":
            command(["rustc", "--edition=2024", "--crate-type", "cdylib", "-O", source,
                     f"--emit=obj={obj},link={image}", "-C", f"link-arg={release['archive']}"], root)
        else:
            command(["clang++", "-std=c++17", "-O2", "-I", include, "-c", source, "-o", obj], root)
            command(["clang++", "-dynamiclib", obj, release["archive"], "-o", image], root)
    except ValueError as error:
        raise BuildError(str(error)) from error
    undefined = command(["nm", "-u", obj], root).decode().splitlines()
    symbols = {tokens[-1].removeprefix("_") for line in undefined if (tokens := line.split())}
    [called] = symbols & {"uncompress2", "uncompress2_z"}
    return image, called


def check_contract(binary, root, contract, header, image):
    completed = subprocess.run([binary, "check-library", contract, image, header],
                               cwd=root, capture_output=True, timeout=90)
    report = json.loads(completed.stdout)
    if completed.returncode == 0:
        evidence = report["baseline_evidence"]["library"]
        verified = report["checked_examples"]
        if evidence["sha256"] != sha256(image.read_bytes()).hexdigest() or len(evidence["passed"]) != verified:
            raise ValueError("verification must bind the exact candidate and every approved example")
        return dict(verified=verified, rejected=0)
    if completed.returncode == 1:
        for diagnostic in report.get("diagnostics", []):
            if "native_failure_summary" in diagnostic:
                return dict(verified=0, rejected=diagnostic["native_failure_summary"]["total_examples"])
    raise ValueError("unexpected contract verification result", report)


def compare(binary, root, contract, header, old, new, cases):
    results = {}
    for arm, extension in (("rust", "rs"), ("cpp", "cpp")):
        project = root / f"{arm}-source-repair"
        project.mkdir()
        filename = f"decoder.{extension}"
        fixed_order = ("written", "consumed")
        previous = adapter(arm, old["symbol"], fixed_order)
        faulty = adapter(arm, new["symbol"], fixed_order[::-1])
        head = initialize(project, {filename: previous}, {filename: faulty})
        source = project / filename
        include = root / new["version"]

        def assess(name):
            try:
                image, called = build(arm, project, source, new, include, name)
            except BuildError:
                return None, dict(build="failed")
            checks = check_contract(binary, project, contract, header, image)
            return image, dict(called=called, **checks)

        _, rejected = assess("fault")
        if rejected != dict(called=new["symbol"], verified=0, rejected=len(cases)):
            raise ValueError("the approved examples must reject the new candidate's wrong slots", rejected)

        reversals = list(candidates(project, head))
        approved_source = command(["git", "show", f"{head}^:{filename}"], project)
        precise = list(token_repairs(approved_source, source.read_bytes()))
        if not reversals or not precise or len(reversals) + len(precise) > MAX_CANDIDATES:
            raise ValueError("the prepared repair search must have a small, nonempty candidate set")

        source.write_bytes(approved_source)
        _, full_revert = assess("all-reverted")
        if full_revert != dict(called=old["symbol"], verified=len(cases), rejected=0):
            raise ValueError("an output-only gate should miss reversal of the API upgrade", full_revert)

        hunks = []
        for index, (path, _, delta) in enumerate(reversals):
            if path != filename:
                raise ValueError("unexpected file in the isolated source history")
            source.write_bytes(faulty)
            command(["git", "apply", "--reverse", "--unidiff-zero", "-"], project, stdin=delta)
            _, outcome = assess(f"hunk-{index}")
            hunks.append(outcome)

        tokens = []
        accepted = []
        independent = None
        for index, revision in enumerate(precise):
            source.write_bytes(revision)
            image, outcome = assess(f"tokens-{index}")
            tokens.append(outcome)
            if outcome == dict(called=new["symbol"], verified=len(cases), rejected=0):
                accepted.append(revision)
                independent = grade_counts(image, cases, old["observations"])

        if (any(row == dict(called=new["symbol"], verified=len(cases), rejected=0)
                for row in hunks)
                or accepted != [adapter(arm, new["symbol"], fixed_order)]
                or independent is None):
            raise ValueError("expected a unique precise repair that a hunk reversal cannot express", hunks, tokens)
        results[arm] = dict(fault=rejected, full_revert=full_revert, git_hunks=hunks, token_pairs=tokens,
                            independent_client=independent)
    return results
