"""Discover broken equivalences between input symbols and score their historical repair."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile

from controls import CPP, build_cpp
from releases import RELEASES, run_client
from word_patch import DOWNSTREAM, REPAIR, UPSTREAM, pinned, transferred_rules

SYMBOLS = range(32, 127)
FLANK = ((), *((c,) for c in SYMBOLS))
CONTEXTS = [(left, right) for left in FLANK for right in FLANK]


def case(mid, context):
    left, right = CONTEXTS[context]
    return (*left, mid, *right)


def collect(client_dir, release, rules, symbols=SYMBOLS):
    version = CPP[release][0]
    rows = {}
    # Stream one bounded row through the version-matched ICU process at a time.
    for mid in symbols:
        samples = [case(mid, i) for i in range(len(CONTEXTS))]
        answers = run_client(client_dir / "client", client_dir, version, RELEASES[release][1],
                             samples, {"ICU_DATA": str(client_dir)}, [rules])
        rows[mid] = bytes(int("1" + answers[s], 2) for s in samples)
    return rows


def differing(left, right):
    return [i for i, (a, b) in enumerate(zip(left, right, strict=True)) if a != b]


def select(base, old, new):
    anchors = {m: ctx for m in old if (ctx := differing(base[m], old[m]))}
    contexts = sorted(set().union(*anchors.values()))
    changed = {m: ctx for m in old if (ctx := [i for i in contexts if old[m][i] != new[m][i]])}
    relations = {}
    for anchor, scope in anchors.items():
        for m in old:
            if m != anchor and all(old[m][i] == old[anchor][i] for i in scope):
                broken = [i for i in scope if new[m][i] != new[anchor][i]]
                if broken:
                    relations[anchor, m] = broken
    return anchors, changed, relations


def shortest(m, contexts):
    return min(contexts, key=lambda i: (len(case(m, i)), case(m, i)))


def view(m, i, old, new):
    return dict(input="".join(map(chr, case(m, i))),
                old=bin(old[m][i])[3:], new=bin(new[m][i])[3:])


def warnings(old, new, changed, relations):
    simple = []
    for m, ctx in changed.items():
        simple.append(dict(middle=chr(m), contexts=len(ctx), witness=view(m, shortest(m, ctx), old, new)))
    pairs = []
    for (a, m), ctx in relations.items():
        i = shortest(m, ctx)
        pairs.append(dict(anchor=chr(a), other=chr(m), contexts=len(ctx),
                          witnesses=[view(a, i, old, new), view(m, i, old, new)]))
    return dict(simple=simple, pairs=pairs)


def grade(anchors, changed, pairs, new, fixed):
    scope = set().union(*anchors.values())

    def examples(mid, ctx):
        return {case(mid, i) for i in ctx}

    full, scoped, simple_hits, pair_hits = set(), set(), set(), set()
    simple_scores, pair_scores = [], []
    for m in new:
        fixes = set(differing(new[m], fixed[m]))
        full.update(examples(m, fixes))
        scoped.update(examples(m, fixes & scope))
        if m in changed:
            hits = fixes.intersection(changed[m])
            simple_hits.update(examples(m, hits))
            simple_scores.append(dict(middle=chr(m), changed_in_repair=len(hits)))
    for (a, m), ctx in pairs.items():
        restored = [i for i in ctx if fixed[a][i] == fixed[m][i]]
        for member in (a, m):
            pair_hits.update(examples(member, [i for i in restored if new[member][i] != fixed[member][i]]))
        pair_scores.append(dict(anchor=chr(a), other=chr(m), restored=len(restored), total=len(ctx)))
    assert simple_hits <= scoped <= full and pair_hits <= scoped
    return dict(distinct_changed_inputs=len(full), changed_in_anchor_scope=len(scoped),
                simple_covered=len(simple_hits), pair_covered=len(pair_hits), simple=simple_scores,
                pairs=pair_scores)


def prepare_clients(assets, temp, clients):
    if clients is None:
        clients = temp / "clients"
        for version, digest in CPP[:2]:
            root = clients / version
            root.mkdir(parents=True)
            build_cpp(assets, version, digest, root)
    return [clients / version for version, _ in CPP[:2]]


def run(assets, temp, clients):
    old_client, new_client = prepare_clients(assets, temp, clients)
    base_file = assets / "icu-70-1-word.txt"
    old_file = assets / "chromium-word.txt"
    pinned(base_file, UPSTREAM[0])
    pinned(old_file, DOWNSTREAM)
    upstream_file, new_file, _, _ = transferred_rules(assets, CPP[1][0], UPSTREAM[1], temp)
    base = collect(old_client, 0, base_file)
    old = collect(old_client, 0, old_file)
    new = collect(new_client, 1, new_file)
    upstream = collect(new_client, 1, upstream_file)
    anchors, changed, pairs = select(base, old, new)
    warn = warnings(old, new, changed, pairs)
    # Freeze the full predictions (including their contexts) before loading later evidence.
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    prediction = digest([anchors, changed, [[a, m, ctx] for (a, m), ctx in pairs.items()]])
    fixed_file = assets / "chromium-after-word.txt"
    pinned(fixed_file, REPAIR["word"][1])
    fixed = collect(new_client, 1, fixed_file)
    return dict(symbols=len(SYMBOLS), contexts=len(CONTEXTS),
                distinct_inputs=sum(len(SYMBOLS)**k for k in (1, 2, 3)),
                anchors={chr(m): len(ctx) for m, ctx in anchors.items()}, predictions_sha256=prediction,
                upstream_changes={chr(m): sum(upstream[m][i] != base[m][i] for i in ctx)
                                  for m, ctx in changed.items()},
                warnings=warn, historical_grade=grade(anchors, changed, pairs, new, fixed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--clients", type=Path, help="reuse clients and data prepared by controls.build_cpp")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        report = run(args.assets.resolve(), Path(tmp), args.clients.resolve() if args.clients else None)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
