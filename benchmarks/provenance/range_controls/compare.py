"""Compare native type-directed implementations and the limits of element-wise lifting."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fmt_range_history import MERGES, QUOTE_FIX, QUOTE_PARENT
from fmt_repair import read_base

SPECS = ("{}", "{:s}", "{:?s}")
WITHHELD = {"mixed": b'AB\t"A\0', "accent": "é".encode(), "wide": "日".encode(),
            "combining": "a\u0301".encode()}


def command(args, cwd):
    p = subprocess.run(args, cwd=cwd, capture_output=True)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors="replace"))
    return p.stdout


def build(work, root, rev):
    path = work / (rev or "cpp")
    path.mkdir()
    cmd = ["clang++", "-std=c++23", "-O2", HERE / "client.cpp"]
    if rev:
        read_base(root, rev, path)
        with tarfile.open(root / (rev + ".tar.gz")) as tar:
            (path / "format.cc").write_bytes(tar.extractfile("fmt-" + rev + "/src/format.cc").read())
        command(["clang++", "-std=c++17", "-O2", "-Iinclude", "-c", "format.cc", "-o", "format.o"], path)
        # Historical library, same source-level configuration as the opt-in trial.
        cmd = ["clang++", "-std=c++20", "-O2", "-DUPSTREAM", "-DFMT_TUPLE_JOIN_SPECIFIERS=1",
               "-Iinclude", HERE / "client.cpp", "format.o"]
    command(cmd + ["-o", "client"], path)
    return output(path)


def rust(work):
    path = work / "rust"
    path.mkdir()
    shutil.copyfile(HERE / "client.rs", path / "client.rs")
    # Rust's tuple traits need arity-specific impls; type parameters stay generic.
    arities = [2, 3, 32]
    impls = ["join_arity!(" + ",".join(f"T{i}:{i}" for i in range(n)) + ");" for n in arities]
    wide = ",".join(map(str, range(32)))
    impls.append('fn wide_tuple() -> String { format!("{:02}", Joined(&(' + wide + '), "|")) }')
    (path / "arities.rs").write_text("\n".join(impls))
    command(["rustc", "--edition=2021", "-O", "client.rs", "-o", "client"], path)
    return output(path)


def output(path):
    records = {}
    for line in command([path / "client"], path).decode("ascii").splitlines():
        key, encoded = line.split("\t")
        if key in records:
            raise ValueError(key)
        if encoded == "!":
            records[key] = None
        elif encoded.startswith("="):
            records[key] = bytes.fromhex(encoded[1:])
        else:
            raise ValueError("invalid output record")
    return records


def infer(empty, pair, atoms):
    if empty is None or pair is None or None in atoms:
        return []
    candidates = []
    for boundary in range(len(empty)+1):
        left, right = empty[:boundary], empty[boundary:]
        if not all(len(s) >= len(empty) and s.startswith(left) and s.endswith(right)
                   for s in [*atoms, pair]):
            continue
        table = [s[len(left):len(s)-len(right)] for s in atoms]
        prefix, suffix = left + table[65], table[66] + right
        if len(pair) >= len(prefix)+len(suffix) and pair.startswith(prefix) and pair.endswith(suffix):
            candidates.append((left, pair[len(prefix):len(pair)-len(suffix)], right, table))
    return candidates


def compose_report(rows, spec):
    empty = rows[f"seq/empty/{spec}"]
    pair = rows[f"seq/delimiter/{spec}"]
    atoms = [rows[f"char/{i}/{spec}"] for i in range(256)]
    candidates = infer(empty, pair, atoms)
    unsupported = empty is None and pair is None and all(atom is None for atom in atoms)
    result = {}
    for name, value in WITHHELD.items():
        actual = rows[f"seq/{name}/{spec}"]
        predictions = {l + sep.join(table[i] for i in value) + r for l,sep,r,table in candidates}
        if unsupported:
            predictions = {None}
        result[name] = dict(matches=predictions == {actual},
                            actual=None if actual is None else actual.hex(),
                            predictions=sorted(None if s is None else s.hex() for s in predictions))
    return dict(candidates=len(candidates), unsupported=unsupported, withheld=result)


def string_output(operations, name, policy):
    if policy == "reject":
        return None
    if policy == "quoted_raw":
        return b'"' + operations[f"string/{name}/raw"] + b'"'
    return operations[f"string/{name}/{policy}"]


def string_policies(reference, implementations, spec):
    # Empty and tab are observations from the required range behavior.
    # The candidate string operation can come from a pre-change implementation.
    training = ("empty", "tab")
    held_out = ("delimiter", *WITHHELD)
    results = {}
    for policy in ("reject", "raw", "quoted_raw", "debug"):
        if all(string_output(implementations["fmt"], name, policy) == reference[f"seq/{name}/{spec}"]
               for name in training):
            results[policy] = {
                arm: [name for name in held_out
                      if string_output(ops, name, policy) != reference[f"seq/{name}/{spec}"]]
                for arm, ops in implementations.items()
            }
    return results


def budget(trace_file):
    cases = json.loads(trace_file.read_text())["cases"]
    costs = {row["id"].split("-")[-1]: row["shared_control"] for row in cases
             if row["id"].startswith("fmtlib__fmt-")}
    treated = set(MERGES)
    if len(costs) != 11 or not treated <= costs.keys():
        raise ValueError("unexpected fmt development cohort")
    fixed = [cost for key, cost in costs.items() if key not in treated]
    floor = median(fixed + [0] * len(treated))
    required_control = floor * 10 / 3
    return dict(cases=len(costs), treated=sorted(treated), control_median=median(costs.values()),
                zero_treatment_median=floor, required_control_median=required_control,
                fixed_below_required_control=sum(cost < required_control for cost in fixed))


def compare(actual, reference, keys):
    mismatches = [k for k in keys if actual[k] != reference[k]]
    result = dict(cases=len(keys), mismatches=len(mismatches))
    if mismatches:
        key = mismatches[0]
        result.update(first=key, expected=repr(reference[key]), got=repr(actual[key]))
    return result


def report(root, work):
    controls = {"cpp": build(work, root, None), "rust": rust(work)}
    groups = {
        "join": ["alias_before", "alias_after", "arity", "empty_element", "mixed_float",
                 "mixed_int", "mixed_text", "numeric_on_text"],
        "nested": [f"nested/{i}" for i in range(128)],
    }
    for spec in SPECS:
        groups[spec] = [f"char/{i}/{spec}" for i in range(128)]
    records = {}
    tasks = json.loads((root / "fmt-tasks.json").read_text())["rows"]
    prior = {"3863": next(r["row"]["base_commit"] for r in tasks
                          if r["row"]["instance_id"] == "fmtlib__fmt-3863"), "5005": QUOTE_PARENT}
    for label, rev in {**MERGES, "5005": QUOTE_FIX}.items():
        reference = build(work, root, rev)
        if reference.keys() != controls["cpp"].keys():
            raise ValueError("incomplete upstream observations")
        encoded = [[k, None if v is None else v.hex()] for k,v in sorted(reference.items())]
        leaf_rev = prior.get(label, rev)
        implementations = {"fmt": build(work, root, leaf_rev) if label in prior else reference, **controls}
        for name, value in {"empty": b"", "tab": b"\t", "delimiter": b"AB", **WITHHELD}.items():
            if any(ops[f"string/{name}/raw"] != value for ops in implementations.values()):
                raise ValueError(f"unequal input bytes for {name}")
        records[label] = dict(commit=rev, string_operations_commit=leaf_rev,
                              sha256=hashlib.sha256(json.dumps(encoded).encode()).hexdigest(),
                              native={arm:{g:compare(r,reference,subset) for g,subset in groups.items()}
                                      for arm,r in controls.items()},
                              composition={spec:compose_report(reference,spec) for spec in SPECS},
                              string_policy_misses={spec:string_policies(reference, implementations, spec)
                                                    for spec in SPECS[1:]})
    return dict(revisions=records,
                budget=budget(HERE.parents[2] / "docs/measurements/maintenance-traces-gpt52.json"))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(report(cli.parse_args().root.resolve(), Path(tmp).resolve()), indent=2, sort_keys=True))
