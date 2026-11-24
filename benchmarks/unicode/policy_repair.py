"""Recover changed rule definitions after one explicit choice of product behavior."""
import argparse
import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from controls import CPP
from policy_relations import collect, differing, prepare_clients
from releases import RELEASES
from word_patch import DOWNSTREAM, REPAIR, UPSTREAM, pinned, transferred_rules

ASSIGNMENT = re.compile(r"^(\$\w+)\s*=\s*(.+);\s*(?:#.*)?$")


def definitions(text):
    names = {}
    for i, line in enumerate(text.splitlines()):
        match = ASSIGNMENT.fullmatch(line)
        if match:
            name, rhs = match.groups()
            if name in names:
                raise ValueError(f"multiple definitions for {name}")
            names[name] = (i, rhs)
        elif re.match(r"^\$\w+\s*=", line):
            raise ValueError("definition outside the single-line search domain")
    return names


def choices(old, new, local):
    baseline, revised, owned = map(definitions, (old, new, local))
    return {name: (owned[name][0], baseline[name][1])
            for name in sorted(baseline.keys() & revised.keys() & owned.keys())
            if baseline[name][1] != revised[name][1] == owned[name][1]}


def rewrite(source, choices, selected):
    lines = source.splitlines(keepends=True)
    for key in selected:
        i, rhs = choices[key]
        match = ASSIGNMENT.fullmatch(lines[i].rstrip("\r\n"))
        begin, end = match.span(2)
        lines[i] = lines[i][:begin] + rhs + lines[i][end:]
    return "".join(lines)


def compiled(root, path):
    data = subprocess.check_output([root / "client", path, "--binary-rules"],
                                   env={**os.environ, "ICU_DATA": str(root)})
    header, binary = data.split(b"\n", 1)
    if header.decode() != f"{CPP[1][0]} {RELEASES[1][1]}" or not binary:
        raise ValueError("incorrect native compiler release or empty rules")
    return binary


def search(temp, new_client, local, slots, expected, scope):
    # Refuse a changed fixture that would silently turn this replay into a large search.
    if len(slots) > 8:
        raise ValueError("enumeration budget exceeded")
    trials, accepted = [], []
    for n in range(len(slots) + 1):
        for selected in combinations(slots, n):
            path = temp / "candidate.txt"
            path.write_text(rewrite(local, slots, selected))
            rules = compiled(new_client, path)
            actual = collect(new_client, 1, path, expected)
            mismatches = sum(actual[m][i] != expected[m][i] for m in expected for i in scope)
            trials.append(dict(revert=selected, violated_examples=mismatches,
                               compiled_sha256=hashlib.sha256(rules).hexdigest()))
            if mismatches == 0:
                accepted.append((selected, rules))
    if accepted:
        minimum = min(len(selected) for selected, _ in accepted)
        winners = [(selected, rules) for selected, rules in accepted if len(selected) == minimum]
    else:
        winners = []
    return trials, winners


def run(assets, temp, clients, anchor, other):
    old_client, new_client = prepare_clients(assets, temp, clients)
    old_file = assets / "icu-70-1-word.txt"
    old = pinned(old_file, UPSTREAM[0]).decode()
    product = assets / "chromium-word.txt"
    pinned(product, DOWNSTREAM)
    new_file, local_file, _, _ = transferred_rules(assets, CPP[1][0], UPSTREAM[1], temp)
    symbols = (anchor, other)
    upstream = collect(old_client, 0, old_file, (anchor,))
    expected = collect(old_client, 0, product, symbols)
    scope = differing(upstream[anchor], expected[anchor])
    if not scope or any(expected[anchor][i] != expected[other][i] for i in scope):
        raise ValueError("chosen characters did not share the previous product behavior")
    local = local_file.read_text()
    slots = choices(old, new_file.read_text(), local)
    trials, winners = search(temp, new_client, local, slots, expected, scope)
    # Only now open the actual fix, for external scoring.
    target = assets / "chromium-after-word.txt"
    pinned(target, REPAIR["word"][1])
    answer = compiled(new_client, target)
    return dict(approved_pair=list(map(chr, symbols)), contexts=len(scope), trials=trials,
                minimum_candidates=[s for s, _ in winners],
                distinct_minimum_binaries=len({rules for _, rules in winners}),
                reference_bytes=len(answer), reference_sha256=hashlib.sha256(answer).hexdigest(),
                matches_reference=[rules == answer for _, rules in winners])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--keep-pair", required=True, nargs=2, metavar=("ANCHOR", "OTHER"))
    parser.add_argument("--clients", type=Path, help="reuse binaries prepared by controls.build_cpp")
    args = parser.parse_args()
    if any(len(c) != 1 or not 32 <= ord(c) <= 126 for c in args.keep_pair) or len(set(args.keep_pair)) != 2:
        parser.error("expected two distinct printable ASCII characters")
    with tempfile.TemporaryDirectory() as tmp:
        result = run(args.assets.resolve(), Path(tmp), args.clients.resolve() if args.clients else None,
                     *map(ord, args.keep_pair))
    args.output.write_text(json.dumps(result, indent=2) + "\n")
