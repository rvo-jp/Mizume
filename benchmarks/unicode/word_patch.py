"""Replay the complete Chromium 70.1 word-break patch on four pinned ICU editions."""
import argparse
from difflib import SequenceMatcher, unified_diff
import hashlib
from itertools import product
import json
from pathlib import Path
import subprocess
import tempfile

from controls import CPP, build_cpp
from releases import RELEASES, run_client

UPSTREAM = (
    "8c623551556473c97f32a1ecc22716c4d73fbf71b8dc500a4b461302ca146171",
    "57d6212cff8acfd9ba87e7d1e7ea0c514e12643d3d5ea5689d88a703a77840e6",
    "18f2d5e78767a4dab7970bc1dd1ed9cb68d9010db1475a1da1778b3de76eec20",
    "18f2d5e78767a4dab7970bc1dd1ed9cb68d9010db1475a1da1778b3de76eec20",
)
PATCH = "583d724a6817d8bb36a7e903721c4c577128269b857e439a53806016e4baa43f"
DOWNSTREAM = "bfed06229c7e54bc0b39c3b7012f1094e3c3bb44bd2b9105626bdeeec7d88159"
RULE = "source/data/brkitr/rules/word.txt"


def pinned(path, digest):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"unexpected contents: {path}")
    return data


def check_transfer(base, downstream, new, merged):
    # An independent byte oracle for this patch: every removed span must occur
    # exactly once in the new version. Preserve every other byte of that version.
    before, after = [s.splitlines(keepends=True) for s in (base, downstream)]
    oracle = new
    for op, a, b, c, d in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if op != "equal":
            span = b"".join(before[a:b])
            if not span or oracle.count(span) != 1:
                raise ValueError("ambiguous span in upstream rules")
            oracle = oracle.replace(span, b"".join(after[c:d]))
    if oracle != merged:
        raise ValueError("Git output lost an upstream or downstream change")


REPAIR = {
    "word": ("1ed24dcfbe83f5e2e4af10ed4675dd15be82e80d7b5af591db9398680855617d",
             "747606575f3290d1adddea91a16105c76821e92654ddd1b408d6e8cbb63cacbb"),
    "word_POSIX": ("4a0eaa6037c2375be7f6a029b1db7ddbcb4e838dd7bba3daa918f73c63a074e2",
                   "37bc50a38f9cd6a732ca29d79cffa54403f35838bde59a95d5554f68f9da4b0d"),
    "word_fi_sv": ("23583f79e196c7795e39f67508f5c14096c35e3912a23a1af96c54eb10b31166",
                   "65ca6453a2288a67e2d3b6765d3048b05fbfe309461936b26b6e59e3ed876a26"),
}


def check_repair(assets, root, version, ucd):
    examples = ("user.name@example.com", "a.b", "a@b", "a:b", "a．b", "1.2", "１．２")
    sequences = [tuple(map(ord, s)) for s in examples]
    report = {}
    for name, hashes in REPAIR.items():
        report[name] = {}
        for stage, digest in zip(("before", "after"), hashes):
            path = assets / f"chromium-{stage}-{name}.txt"
            pinned(path, digest)
            results = run_client(root / "client", root, version, ucd, sequences,
                                 {"ICU_DATA": str(root)}, [path])
            report[name][stage] = dict(zip(examples, [results[s] for s in sequences], strict=True))
        if report[name]["after"]["a@b"] != "11" or report[name]["before"]["a@b"] != "00":
            raise AssertionError("failed to reproduce the published separator change")
    return report


def transferred_rules(assets, version, rule_digest, root):
    old_file = assets / "icu-70-1-word.txt"
    new_file = assets / f"icu-{version.replace('.', '-')}-word.txt"
    chromium = assets / "chromium-word.txt"
    old = pinned(old_file, UPSTREAM[0])
    new = pinned(new_file, rule_digest)
    down = pinned(chromium, DOWNSTREAM)
    patch = pinned(assets / "chromium-wordbrk.patch", PATCH)
    target = root / RULE
    target.parent.mkdir(parents=True)
    target.write_bytes(new)
    direct = subprocess.run(["git", "apply", "-"], input=patch, cwd=root, capture_output=True)
    if version == "70.1" and (direct.returncode or target.read_bytes() != down):
        raise ValueError("original patch does not reconstruct the published downstream")
    merge = subprocess.run(["git", "merge-file", "-p", new_file, old_file, chromium], capture_output=True)
    if merge.returncode not in (0, 1) or direct.returncode not in (0, 1):
        raise ValueError("failed to execute Git comparison")
    target.write_bytes(new)
    delta = "".join(unified_diff(old.decode().splitlines(True), down.decode().splitlines(True),
                                 "a/" + RULE, "b/" + RULE, n=0))
    subprocess.run(["git", "apply", "--unidiff-zero", "-"], cwd=root, input=delta.encode(), check=True)
    check_transfer(old, down, new, target.read_bytes())

    return new_file, target, direct.returncode == 0, merge.returncode == 0


def evaluate(assets, version, digest, rule_digest, ucd, root, repair):
    new_file, target, direct, merge = transferred_rules(assets, version, rule_digest, root)
    build_cpp(assets, version, digest, root)
    cases = {a + x + b for a, x, b in product("a1１@", [".", "．", ":", "：", "·", ".\u0301"], "b2２@")}
    cases.update(["a.b.c", "i.e.", "a@b", "a:b", "ab", "1２", "１２", "１．２", "１.２"])
    seqs = [tuple(map(ord, s)) for s in sorted(cases)]
    def check(rules):
        return run_client(root / "client", root, version, ucd, seqs, {"ICU_DATA": str(root)}, [rules])
    left, right = check(new_file), check(target)
    probes = {s: [left[tuple(map(ord, s))], right[tuple(map(ord, s))]]
              for s in ("a.b", "a．b", "1.2", "１．２", "１２", "a:b", "a@b", "i.e.")}
    for key in ("a.b", "a．b"):
        if probes[key][1] != "11":
            raise ValueError("local hostname separators lost")
    for key in ("1.2", "１．２"):
        if probes[key] != ["00", "00"]:
            raise ValueError("numeric grouping lost")
    report = dict(icu=version, direct_patch=direct, three_way=merge,
                zero_context_exact=True, merged_sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
                native_cases=len(seqs), differing_cases=sum(left[s] != right[s] for s in seqs),
                upstream_then_tailored=probes)
    if repair:
        report["chromium_repair"] = check_repair(assets, root, version, ucd)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--release", required=True, choices=[v for v, _ in CPP])
    parser.add_argument("--repair", action="store_true", help="also grade the actual Chromium ICU 72.1 repair")
    args = parser.parse_args()
    if args.repair and args.release != "72.1":
        parser.error("the Chromium repair uses ICU 72.1")
    i = [v for v, _ in CPP].index(args.release)
    with tempfile.TemporaryDirectory() as tmp:
        result = evaluate(args.assets.resolve(), *CPP[i], UPSTREAM[i], RELEASES[i][1], Path(tmp), args.repair)
    args.output.write_text(json.dumps(result, ensure_ascii=False) + "\n")
