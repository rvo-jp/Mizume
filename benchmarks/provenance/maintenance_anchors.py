"""Track accepted source lines into later repairs and into actual pre-edit tool output."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
import subprocess

from maintenance_symbols import containing, functions
from maintenance_search import CODE, sources, targets
from maintenance_traces import missing_tool_calls, projected_cost

# The merged PRs in the two development cohorts. Eligibility is Git ancestry.
MERGES = {
    "bat": {562: "72152296", 1892: "d6ed5e67", 2201: "9c7ca339", 2260: "9a924b44",
            2393: "416845dc", 2650: "5a240f36", 2835: "2086cd26", 3108: "ce7a3d9f"},
    "fmt": {1683: "96c18b26", 2310: "a70a4ae0", 2317: "98b9ff47", 2457: "a44c8f65",
            3158: "66d71a1b", 3248: "a585571e", 3272: "39971eb3", 3729: "b87ea22e",
            3750: "6025bd7c", 3863: "0861db50", 3901: "6c7cc6a0"},
}
MEASUREMENTS = Path(__file__).resolve().parents[2] / "docs/measurements"


def product(path):
    return path.startswith(("src/", "include/")) and Path(path).suffix in CODE


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True)


def ancestor(repo, earlier, later):
    result = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", earlier, later])
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.returncode == 0


RANGES = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)


def spans(delta):
    # A zero-count range denotes the gap *after* the reported line number.
    for a, n, b, m in RANGES.findall(delta):
        n, m = int(n or 1), int(m or 1)
        yield int(a) - bool(n), n, int(b) - bool(m), m


def carried_lines(original, newer, hunks):
    mapping = {}
    before = after = 0
    for a, n, b, m in hunks:
        if original[before:a] != newer[after:b]:
            raise ValueError("misaligned unchanged block")
        mapping.update((i, after+i-before) for i in range(before, a))
        before, after = a+n, b+m
    if original[before:] != newer[after:]:
        raise ValueError("misaligned trailing block")
    mapping.update((i, after+i-before) for i in range(before, len(original)))
    return mapping


def file_destinations(repo, merge, base):
    output = git(repo, "diff", "--name-status", "--find-renames", merge, base)
    changed = {}
    for line in output.splitlines():
        kind, *paths = line.split("\t")
        if kind.startswith("R"):
            changed[paths[0]] = paths[1]
        elif kind == "D":
            changed[paths[0]] = None
    return changed


def carry(repo, merge, base, sites, files):
    changed = file_destinations(repo, merge, base)
    result = defaultdict(set)
    carried_scopes = defaultdict(set)
    original_names = set()
    paths = set()
    for path, indices in sites.items():
        original_text = git(repo, "show", f"{merge}:{path}")
        original = original_text.splitlines()
        scopes = containing(functions(original_text, path.endswith(".rs")), indices)
        original_names.update(scope.name for scope in scopes)
        dest = changed.get(path, path)
        if dest not in files:
            continue
        paths.add(dest)
        delta = git(repo, "diff", "--no-ext-diff", "--unified=0", "--diff-algorithm=histogram",
                    f"{merge}:{path}", f"{base}:{dest}")
        mapping = carried_lines(original, files[dest], spans(delta))
        result[dest].update(mapping[i]+1 for i in indices if i in mapping)
        # Any surviving substantive line can carry a source annotation into a
        # new enclosing function, including split functions with new names.
        surviving = {mapping[i] for scope in scopes for i in range(scope.start, scope.end+1)
                     if i in mapping and len(original[i].strip()) >= 12}
        newer_scopes = functions("\n".join(files[dest]), dest.endswith(".rs"))
        carried_scopes[dest].update(containing(newer_scopes, surviving))
    return paths, result, carried_scopes, original_names


def additions(repo, merge):
    """Index the nontrivial added lines of a merged product edit; ignore context and tests."""
    patch = git(repo, "diff", "--no-color", "--no-ext-diff", "--unified=0", merge+"^1", merge,
                "--", "src/", "include/")
    path = None
    in_hunk = False
    signatures = set()
    sites = defaultdict(set)
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            path = None
            in_hunk = False
        elif not in_hunk and line.startswith("+++ b/"):
            path = line[6:]
            if product(path):
                sites[path] = set()
        elif line.startswith("@@ "):
            in_hunk = True
            if path in sites:
                (_, _, start, length), = spans(line)
                if length:
                    sites[path].update(range(start, start+length))
                else:
                    # For a deletion-only edit, remember both sides of the gap.
                    sites[path].update((start-1, start))
        elif in_hunk and path in sites and line.startswith("+"):
            body = line[1:].strip()
            if len(body) >= 12 and re.search("[A-Za-z_]", body):
                signatures.add(body)
    return dict(sites), signatures


def read_hits(messages, inspection_calls, by_text):
    """Accept plain lines, grep -n lines and nl -ba lines from recorded stdout."""
    turns = [m for m in messages if m.get("usage")]
    replies = {m["call_id"]: m["extra"]["raw_output"] for m in messages if m.get("type") == "function_call_output"}
    hits = {}
    for i, turn in enumerate(turns[:inspection_calls]):
        seen = set()
        for action in turn["extra"]["actions"]:
            for line in replies[action["tool_call_id"]].splitlines():
                text = re.sub(r"^(?:(?:[\w./-]+:)?\d+:|\s*\d+\t)", "", line).strip()
                seen.update(by_text.get(text, ()))
        if seen:
            hits[i] = sorted(seen)
    return hits


def inspect(root, project, rows, costs):
    repo = root / (project+"-history.git")
    merged = {n: git(repo, "rev-parse", commit+"^{commit}").strip() for n, commit in MERGES[project].items()}
    labels = {n: additions(repo, rev) for n, rev in merged.items()}
    results = []
    for row in rows:
        key, base = row["instance_id"], row["base_commit"]
        number = int(key.rsplit("-", 1)[1])
        if not ancestor(repo, base, merged[number]) or base == merged[number]:
            raise ValueError(("inconsistent upstream revision", key))
        prior = [n for n, rev in merged.items() if ancestor(repo, rev, base)]
        texts = defaultdict(set)
        paths = set()
        git_lines = defaultdict(lambda: defaultdict(set))
        git_scopes = defaultdict(lambda: defaultdict(set))
        name_labels = defaultdict(set)
        files = sources(root / (base+".tar.gz"), base)
        for n in prior:
            changed_paths, signatures = labels[n]
            carried_paths, carried, scopes, names = carry(repo, merged[n], base, changed_paths, files)
            for name in names:
                name_labels[name].add(n)
            for dest, scope_set in scopes.items():
                for scope in scope_set:
                    git_scopes[dest][scope].add(n)
            paths.update(carried_paths)
            for dest, positions in carried.items():
                for pos in positions:
                    git_lines[dest][pos].add(n)
            for s in signatures:
                texts[s].add(n)
        locations = defaultdict(list)
        for path, lines in files.items():
            if product(path):
                for i, line in enumerate(lines, 1):
                    if line.strip() in texts:
                        locations[line.strip()].append((path, i))
        unique = {s: texts[s] for s, locs in locations.items() if len(locs) == 1}
        mapped = defaultdict(dict)
        for s, origins in unique.items():
            path, i = locations[s][0]
            mapped[path][i] = origins
        hunks, _ = targets(row["patch"], files)
        hunk_hits = []
        for path, positions in hunks:
            near = defaultdict(set)
            for line, origins in mapped[path].items():
                distance = min(abs(p-line) for p in positions)
                if distance <= 5:
                    for origin in origins:
                        near[origin].add(distance)
            git_near = {}
            for pos in positions:
                for i in range(pos-5, pos+6):
                    for n in git_lines[path].get(i, ()):
                        git_near[n] = min(git_near.get(n, 6), abs(pos-i))
            enclosing = containing(functions("\n".join(files[path]), path.endswith(".rs")), {p-1 for p in positions})
            inherited = sorted({n for scope in enclosing for n in git_scopes[path].get(scope, ())})
            same_name = sorted({n for scope in enclosing for n in name_labels.get(scope.name, ())})
            hunk_hits.append(dict(functions=sorted({s.name for s in enclosing}), inherited_function=inherited,
                                  same_function_name=same_name, path=path, old_lines=sorted(positions), prior_file=path in paths,
                                  git_within_five=git_near,
                                  nearest_within_five={n: min(ds) for n, ds in sorted(near.items())}))
        rec = costs[key]
        raw = (root/(key+".traj.json")).read_bytes()
        if sha256(raw).hexdigest() != rec["sha256"]:
            raise ValueError(("unknown trace", key))
        messages = json.loads(raw)["messages"]
        turns = [m for m in messages if m.get("usage")]
        prompts = [m["usage"]["input_tokens"] for m in turns]
        shared = set(missing_tool_calls(turns, messages)) | set(range(len(turns)-rec["export_calls"], len(turns)))
        if projected_cost(prompts, shared) != rec["shared_control"]:
            raise ValueError(("different control", key))
        hits = read_hits(messages, rec["inspection_calls"], unique)
        results.append(dict(id=key, base=base, merge=merged[number], prior=prior,
                            added_signatures=len(labels[number][1]), unique_current_lines=len(unique),
                            ambiguous_current_lines=sum(len(locs)>1 for locs in locations.values()),
                            upstream_hunks=hunk_hits, inspection_calls=rec["inspection_calls"],
                            visible_old_lines_by_call={i+1: origins for i, origins in hits.items()},
                            shared_control=rec["shared_control"],
                            free_matching_inspections=projected_cost(prompts, shared | set(hits))))
    return results


def paired_costs(cases, costs):
    """Give the entire later repair away, while charging the common initial repair."""
    by_number = {int(c["id"].rsplit("-", 1)[1]): c["id"] for c in cases}
    pairs = []
    for case in cases:
        later = costs[case["id"]]
        related = {n for h in case["upstream_hunks"] for n in (*h["inherited_function"], *h["git_within_five"])}
        for n in sorted(related):
            first = costs[by_number[n]]
            before = first["shared_control"]
            control = later["shared_control"]
            common_search = later["empty_capsule"] + 256*later["tail_calls"]
            pairs.append(dict(first=first["id"], later=later["id"], first_public_pass=first["resolved"],
                              later_public_pass=later["resolved"], first_input=before, later_input=control,
                              later_after_common_search=common_search,
                              budget_left=(3*(before+control))//10-before,
                              budget_left_after_common_search=(3*(before+common_search))//10-before))
    return pairs


def run(root):
    costs = {r["id"]: r for r in json.loads((MEASUREMENTS/"maintenance-traces-gpt52.json").read_text())["cases"]}
    output = {}
    for project, commits in MERGES.items():
        data = json.loads((root/(project+"-tasks.json")).read_text())
        rows = [r["row"] for r in data["rows"]]
        if data["partial"] or len(rows) != len(commits) or {int(r["version"]) for r in rows} != set(commits):
            raise ValueError(("incomplete cohort", project))
        cases = inspect(root, project, rows, costs)
        screens = {}
        for label in ("line", "five_lines", "git_line", "git_five_lines", "function", "function_or_name", "file"):
            eligible = []
            for c in cases:
                hunks = c["upstream_hunks"]
                if label == "file":
                    hit = any(h["prior_file"] for h in hunks)
                elif label in ("function", "function_or_name"):
                    hit = any(h["inherited_function"] or (label == "function_or_name" and h["same_function_name"])
                              for h in hunks)
                else:
                    bound = 0 if label in ("line", "git_line") else 5
                    field = "git_within_five" if label.startswith("git_") else "nearest_within_five"
                    hit = any(d <= bound for h in hunks for d in h[field].values())
                if hit:
                    eligible.append(c["id"])
            remaining = [0 if c["id"] in eligible else c["shared_control"] for c in cases]
            screens[label] = dict(eligible=eligible, median_with_free_tasks=median(remaining),
                                  total_with_free_tasks=sum(remaining))
        output[project] = dict(cases=cases, pairs=paired_costs(cases, costs), free_task_screens=screens,
                               control_total=sum(c["shared_control"] for c in cases),
                               control_median=median(c["shared_control"] for c in cases),
                               free_inspection_median=median(c["free_matching_inspections"] for c in cases))
    return output


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    print(json.dumps(run(cli.parse_args().root), indent=2, sort_keys=True))
