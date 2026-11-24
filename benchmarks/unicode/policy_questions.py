"""Choose a minimum nonadaptive set of distinguishing inputs for accepted rule variants."""
import argparse
import hashlib
from itertools import combinations
import json
from pathlib import Path
import re
import tempfile

from policy_profiles import prepare_profiles, tree
from policy_relations import CONTEXTS, SYMBOLS, case, collect
from policy_repair import compiled, definitions, rewrite, search
from releases import RELEASES, run_client
from controls import CPP


def probe_alphabet(assets):
    old = definitions(tree(assets, "up-70")["word.txt"].read_text())
    fork = definitions(tree(assets, "old")["word.txt"].read_text())
    symbols = set(SYMBOLS)
    for name, (_, rhs) in fork.items():
        if name in old and old[name][1] != rhs:
            for side in (rhs, old[name][1]):
                symbols.update(int(s, 16) for s in re.findall(r"\\u([0-9a-fA-F]{4})", side))
    return sorted(symbols)


def best_cover(masks):
    # For each attainable union, keep the best plan under the registered tie breakers.
    best = {0: ()}
    def rank(plan):
        return len(plan), sum(map(len, plan)), plan
    goal = 0
    for mask, example in sorted(masks.items(), key=lambda item: item[1]):
        goal |= mask
        for prev, plan in list(best.items()):
            union = prev | mask
            if union != prev:
                candidate = (*plan, example)
                if union not in best or rank(candidate) < rank(best[union]):
                    best[union] = candidate
    return best[goal]


def questions(candidates, alphabet):
    pairs = list(combinations(range(len(candidates)), 2))
    masks = {}
    for mid in alphabet:
        rows = [c[mid] for c in candidates]
        if not rows or all(row == rows[0] for row in rows[1:]):
            continue
        # Many flank contexts yield the same vector of predictions. Keep the
        # shortest representative of each vector before constructing pair masks.
        signatures = {}
        for i, answers in enumerate(zip(*rows, strict=True)):
            if len(set(answers)) == 1:
                continue
            sample = case(mid, i)
            if answers not in signatures or (len(sample), sample) < signatures[answers]:
                signatures[answers] = (len(sample), sample)
        for answers, (length, sample) in signatures.items():
            mask = sum(1 << k for k, (a, b) in enumerate(pairs) if answers[a] != answers[b])
            if mask not in masks or (length, sample) < (len(masks[mask]), masks[mask]):
                masks[mask] = sample
    return best_cover(masks)


def answers(client, path, probes):
    # Empty plans have exactly one possible observed response.
    if not probes:
        return ()
    result = run_client(client / "client", client, CPP[1][0], RELEASES[1][1], probes,
                        {"ICU_DATA": str(client)}, [path])
    return tuple(result[p] for p in probes)


def evaluate(assets, temp, clients, symbols):
    client, expected, scope, profiles, _ = prepare_profiles(assets, temp, clients, symbols)
    alphabet = probe_alphabet(assets)
    rows, plans, predictions = {}, {}, {}
    for name, (source, slots) in profiles.items():
        text = source.read_text()
        trials, _ = search(temp, client, text, slots, expected, scope)
        accepted = {}
        for t in trials:
            digest = t["compiled_sha256"]
            if t["violated_examples"] or digest in accepted:
                continue
            path = temp / digest
            path.write_text(rewrite(text, slots, t["revert"]))
            accepted[digest] = path
        if len(accepted) > 1:
            for digest, path in accepted.items():
                if digest not in rows:
                    rows[digest] = collect(client, 1, path, alphabet)
            probes = questions([rows[d] for d in accepted], alphabet)
        else:
            probes = ()
        plans[name] = probes
        predictions[name] = {d: answers(client, p, probes) for d, p in accepted.items()}

    actual = tree(assets, "after")
    report = {}
    for name, probes in plans.items():
        predicted = predictions[name]
        target = actual[name]
        response = answers(client, target, probes)
        compatible = [d for d, value in predicted.items() if value == response]
        target_hash = hashlib.sha256(compiled(client, target)).hexdigest()
        report[name] = dict(accepted_native=len(predicted), observed_classes=len(set(predicted.values())),
                            questions=["".join(map(chr, p)) for p in probes],
                            predictions=predicted, reference_response=response, compatible=compatible,
                            unique_matches_reference=compatible == [target_hash])
    return dict(approved_pair=list(map(chr, symbols)), central_alphabet=alphabet,
                flank_contexts=len(CONTEXTS), profiles=report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--clients", type=Path)
    parser.add_argument("--keep-pair", required=True, nargs=2)
    args = parser.parse_args()
    if not all(len(c) == 1 and ord(c) in SYMBOLS for c in args.keep_pair) or len(set(args.keep_pair)) != 2:
        parser.error("select two distinct printable ASCII symbols")
    with tempfile.TemporaryDirectory() as tmp:
        result = evaluate(args.assets.resolve(), Path(tmp), args.clients.resolve() if args.clients else None,
                          tuple(map(ord, args.keep_pair)))
    args.output.write_text(json.dumps(result, indent=2) + "\n")
