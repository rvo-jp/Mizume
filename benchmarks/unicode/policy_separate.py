"""Choose a witness from compiler-derived classes for two remaining historical repairs."""
import argparse
import hashlib
from itertools import product
import json
from pathlib import Path
import subprocess
import tempfile

from policy_profiles import prepare_profiles, tree
from policy_questions import answers
from policy_relations import prepare_clients
from policy_repair import compiled, rewrite, search


def build_reader(root):
    subprocess.run(["clang++", "-std=c++17", "-O2", "-I", root / "icu/source/common",
                    Path(__file__).with_name("icu_categories.cpp"), root / "build/lib/libicuuc.a",
                    root / "build/stubdata/libicudata.a", "-o", root / "categories"], check=True)


def ranges(reader, root, binary):
    path = root / "rules.bin"
    path.write_bytes(binary)
    output = subprocess.check_output([reader, path], text=True)
    result = [tuple(map(int, line.split())) for line in output.splitlines()]
    if not result or result[-1][0] != 0x10ffff or any(a[0] >= b[0] for a,b in zip(result, result[1:])):
        raise ValueError("incomplete category ranges")
    return result


def representatives(left, right):
    a = b = start = 0
    reps = {}
    scalars = 0
    while a < len(left) and b < len(right):
        end = min(left[a][0], right[b][0])
        count = end + 1 - start - max(0, min(end+1, 0xe000) - max(start, 0xd800))
        if count:
            rep = start if not 0xd800 <= start < 0xe000 else 0xe000
            reps.setdefault((left[a][1], right[b][1]), rep)
        scalars += count
        a += int(left[a][0] == end)
        b += int(right[b][0] == end)
        start = end + 1
    if scalars != 0x110000 - 0x800 or a != len(left) or b != len(right):
        raise ValueError("incomplete joint scalar classification")
    return scalars, sorted(reps.values())


def evaluate(assets, temp, clients, profile, accepted_pair, replies):
    if clients is None:
        _, native = prepare_clients(assets, temp, None)
        build_reader(native)
        clients = native.parent
    client, expected, ctx, profiles, _ = prepare_profiles(assets, temp, clients, accepted_pair)
    path, slots = profiles[profile]
    trials, _ = search(temp, client, path.read_text(), slots, expected, ctx)
    accepted = {}
    for t in trials:
        digest = t["compiled_sha256"]
        if t["violated_examples"] or digest in accepted:
            continue
        candidate = temp / digest
        candidate.write_text(rewrite(path.read_text(), slots, t["revert"]))
        if answers(client, candidate, replies) == tuple(replies.values()):
            accepted[digest] = candidate
    if len(accepted) != 2:
        raise ValueError(f"two different binaries required, got {len(accepted)}")
    left, right = accepted.values()
    partitions = [ranges(client / "categories", temp, compiled(client, p)) for p in (left, right)]
    count, alphabet = representatives(*partitions)
    witness = None
    checked = 0
    for length in (1, 2, 3):
        probes = list(product(alphabet, repeat=length))
        output = [answers(client, path, probes) for path in (left, right)]
        checked += len(probes)
        for p, a, b in zip(probes, *output, strict=True):
            if a != b:
                witness = p, a, b
                break
        if witness:
            break
    report = dict(profile=profile, distinct_scalars=count, representatives=alphabet,
                  tested=checked, candidate_hashes=list(accepted), witness=None)
    if witness:
        p, a, b = witness
        target = tree(assets, "after")[profile]
        response, = answers(client, target, [p])
        approved = [h for h, ans in zip(accepted, (a, b)) if ans == response]
        report["witness"] = dict(codepoints=p, predictions=[a, b], reference_response=response,
                                 compatible=approved, unique_matches_reference=approved ==
                                 [hashlib.sha256(compiled(client, target)).hexdigest()])
    return report


def decision(text):
    sample, sep, result = text.rpartition("=")
    if not sep or not sample or len(result) != len(sample) - 1 or set(result) - {"0", "1"}:
        raise argparse.ArgumentTypeError("expected INPUT=BOUNDARIES")
    return tuple(map(ord, sample)), result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--clients", type=Path)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--keep-pair", nargs=2, required=True)
    parser.add_argument("--reply", action="append", type=decision, required=True)
    args = parser.parse_args()
    if len(set(args.keep_pair)) != 2 or not all(len(s) == 1 and 32 <= ord(s) <= 126 for s in args.keep_pair):
        parser.error("select two distinct printable ASCII symbols")
    replies = dict(args.reply)
    if len(replies) != len(args.reply):
        parser.error("duplicate reply")
    with tempfile.TemporaryDirectory() as tmp:
        result = evaluate(args.assets.resolve(), Path(tmp), args.clients.resolve() if args.clients else None,
                          args.profile, tuple(map(ord, args.keep_pair)), replies)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
