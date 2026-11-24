"""Measure how far one approved behavior transfers across real locale-rule splits."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from policy_relations import collect, differing, prepare_clients
from policy_repair import choices, compiled, definitions, rewrite, search
from controls import CPP
from releases import RELEASES, run_client

DIR = "source/data/brkitr/rules"
FORK = "https://chromium.googlesource.com/chromium/deps/icu.git/+/"
TREES = {
    "up-70": ("release-70-1", "06629725cd9c7dbf47b478b583a31b8cb1fe0964"),
    "up-72": ("release-72-1", "b2459c97f5f10d68e16cf95c516afc2dfd067958"),
    "old": ("fe915d8483e68419abd481c4d54396e895aaa159", "b70eff6867a8776b6867703dd2e0dac1f4191436"),
    "before": ("12df68d441322eb8b4bc8a84b0c94d9fb0c14a69", "18cc5c36ef079b948798b5a91ebff3747dda5ff7"),
    "after": ("b2a3b8b24f77c99b6a0ca56bbf9dcc6621415984", "2d3f85f633f07ef80eefea9a6e7c71391ef8d749"),
}


def object_id(kind, content):
    return hashlib.sha1(kind + b" " + str(len(content)).encode() + b"\0" + content).hexdigest()


def get(url):
    return subprocess.check_output(["curl", "-fsSL", url])


def tree(assets, stage, fetch=False):
    rev, expected = TREES[stage]
    upstream = stage.startswith("up-")
    listing = assets / (stage + "-rules.json")
    if fetch and not listing.exists():
        url = (f"https://api.github.com/repos/unicode-org/icu/contents/icu4c/{DIR}?ref={rev}"
               if upstream else f"{FORK}{rev}/{DIR}/?format=JSON")
        listing.write_bytes(get(url))
    raw = listing.read_bytes()
    if upstream:
        items = json.loads(raw)
        if any(i["type"] != "file" for i in items):
            raise ValueError("expected a flat rule directory")
        entries = {i["name"]: i["sha"] for i in items}
    else:
        items = json.loads(raw.split(b"\n", 1)[1])["entries"]
        if any(i["mode"] != 0o100644 for i in items):
            raise ValueError("unexpected Git mode")
        entries = {i["name"]: i["id"] for i in items}
    content = b"".join(b"100644 " + name.encode() + b"\0" + bytes.fromhex(oid)
                       for name, oid in sorted(entries.items()))
    if object_id(b"tree", content) != expected:
        raise ValueError(f"{stage}: incorrect Git tree")
    profiles = {}
    for name, oid in entries.items():
        if not (name.startswith("word") and name.endswith(".txt")):
            continue
        path = assets / (oid + ".icu-rule")
        if fetch and not path.exists():
            if upstream:
                data = get(f"https://raw.githubusercontent.com/unicode-org/icu/{rev}/icu4c/{DIR}/{name}")
            else:
                data = base64.b64decode(get(f"{FORK}{rev}/{DIR}/{name}?format=TEXT"), validate=True)
            if object_id(b"blob", data) != oid:
                raise ValueError(f"{stage}/{name}: downloaded blob differs")
            path.write_bytes(data)
        if object_id(b"blob", path.read_bytes()) != oid:
            raise ValueError(f"{stage}/{name}: cached blob differs")
        profiles[name] = path
    return profiles


def permitted(old_up, new_up, local, old_default, product_default):
    slots = choices(old_up, new_up, local)
    prior, product, current, owned = map(definitions, (old_default, product_default, new_up, local))
    for name in prior.keys() & product.keys() & current.keys() & owned.keys():
        if product[name][1] == prior[name][1] or owned[name][1] != current[name][1]:
            continue
        if product[name][1] != owned[name][1]:
            value = (owned[name][0], product[name][1])
            if name in slots and value != slots[name]:
                raise ValueError("two distinct historical alternatives at one declaration")
            slots[name] = value
    return dict(sorted(slots.items()))


def prepare_profiles(assets, temp, clients, symbols):
    up_old, up_new, old, new = [tree(assets, s) for s in ("up-70", "up-72", "old", "before")]
    old_client, new_client = prepare_clients(assets, temp, clients)
    anchor, other = symbols
    expected = collect(old_client, 0, old["word.txt"], symbols)
    upstream = collect(old_client, 0, up_old["word.txt"], (anchor,))
    ctx = differing(expected[anchor], upstream[anchor])
    if not ctx or any(expected[anchor][i] != expected[other][i] for i in ctx):
        raise ValueError("relation absent from old default product")
    default = up_old["word.txt"].read_text()
    fork = old["word.txt"].read_text()
    profiles = {}
    for name in sorted(up_old.keys() | up_new.keys() | old.keys() | new.keys()):
        # All four product files exist in the pinned 72.1 parent.
        path = new[name]
        if name in up_new:
            base = up_old.get(name, up_old["word.txt"]).read_text()
            slots = permitted(base, up_new[name].read_text(), path.read_text(), default, fork)
        else:
            slots = {}
        profiles[name] = path, slots
    inventories = {s: sorted(x) for s, x in zip(("up-70", "up-72", "old", "before"),
                                               (up_old, up_new, old, new))}
    return new_client, expected, ctx, profiles, inventories


def evaluate(assets, temp, clients, symbols):
    new_client, expected, ctx, profiles, inventories = prepare_profiles(assets, temp, clients, symbols)
    reports, outputs = {}, {}
    for name, (path, slots) in profiles.items():
        seed = compiled(new_client, path)
        trials, winners = search(temp, new_client, path.read_text(), slots, expected, ctx)
        minimal = {rules for _, rules in winners}
        selected = next(iter(minimal)) if len(minimal) == 1 else None
        reports[name] = dict(old_name=name in inventories["old"], upstream_72=name in inventories["up-72"],
                             editable=list(slots),
                             prior_violations=trials[0]["violated_examples"], searched=len(trials),
                             minimum_candidates=[s for s, _ in winners],
                             distinct_minimum_binaries=len(minimal))
        chosen_path = None
        if selected is not None:
            chosen_path = temp / name
            chosen_path.write_text(rewrite(path.read_text(), slots, winners[0][0]))
        outputs[name] = seed, selected, chosen_path, trials
    # Scope selection and both candidate sets are fixed before reading the later release.
    actual = tree(assets, "after")
    if actual.keys() != reports.keys():
        raise ValueError("grade requires explicit handling of added or deleted files")
    for name, path in actual.items():
        target = compiled(new_client, path)
        seed, chosen, chosen_path, trials = outputs[name]
        before = reports[name]["old_name"]
        report = reports[name]
        report["historical_change"] = seed != target
        for strategy, selected in (("all", chosen), ("existing_names", chosen if before else seed)):
            report[strategy] = dict(matches=selected == target,
                                    changed=None if selected is None else selected != seed)
        digest = hashlib.sha256(target).hexdigest()
        report["actual_sha256"] = digest
        report["accepted_matching_reference"] = [t["revert"] for t in trials
                                                  if t["violated_examples"] == 0 and t["compiled_sha256"] == digest]
        if chosen_path is not None:
            # Reuse the previously published repair probes only after both policies are frozen.
            cases = ["user.name@example.com", "a.b", "a@b", "a:b", "a．b", "1.2", "１．２"]
            seqs = [tuple(map(ord, s)) for s in cases]
            reference, candidate = [run_client(new_client / "client", new_client, CPP[1][0], RELEASES[1][1],
                                            seqs, {"ICU_DATA": str(new_client)}, [rules])
                                 for rules in (path, chosen_path)]
            report["probe_disagreements"] = {s: {"candidate": candidate[seq], "actual": reference[seq]}
                                             for s, seq in zip(cases, seqs) if reference[seq] != candidate[seq]}
    return dict(approved_pair=list(map(chr, symbols)), contexts=len(ctx),
                inventories=inventories, profiles=reports)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("--fetch", action="store_true", help="prepare and verify the five pinned source trees")
    parser.add_argument("--clients", type=Path, help="reuse version-matched native clients")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--keep-pair", nargs=2, metavar=("ANCHOR", "OTHER"))
    args = parser.parse_args()
    assets = args.assets.resolve()
    if args.fetch:
        for stage in TREES:
            tree(assets, stage, fetch=True)
    if args.output is not None:
        if (not args.keep_pair or any(len(c) != 1 or not 32 <= ord(c) <= 126 for c in args.keep_pair)
                or len(set(args.keep_pair)) != 2):
            parser.error("select two distinct ASCII symbols with --keep-pair")
        with tempfile.TemporaryDirectory() as tmp:
            result = evaluate(assets, Path(tmp), args.clients.resolve() if args.clients else None,
                              tuple(map(ord, args.keep_pair)))
        args.output.write_text(json.dumps(result, indent=2) + "\n")
    elif not args.fetch:
        parser.error("select --fetch or --output")
