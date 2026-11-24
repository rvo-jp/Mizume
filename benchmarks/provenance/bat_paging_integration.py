"""Carry the five accepted first-release edits through the intervening public mainline."""
import argparse
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import re
import subprocess
import tempfile

from bat_observer_source import argument_ids, relations
from bat_paging import KEYS, build, observe, official_tests, probe_environment, scenarios
from bat_paging_api_edits import diagnostics, historical_substitutions, repair
from bat_paging_controls import HASHES
from bat_paging_saved_checks import run_checks, saved_checks
from bat_paging_history import GOOD, additional_cases, historical_tests, output_record
from maintenance_ci import MEASUREMENTS
from native_source import extract, patch


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args])


def alternatives(work, ours, old, new):
    """Return the two fixed side preferences and all per-hunk combinations."""
    if ours == old or ours == new:
        return new, new, [new], 0
    if old == new:
        return ours, ours, [ours], 0
    paths = [work / n for n in ("current", "ancestor", "incoming")]
    for path, data in zip(paths, (ours, old, new), strict=True):
        if any(line.startswith((b"<<<<<<<", b"=======", b">>>>>>>")) for line in data.splitlines()):
            raise ValueError("source resembles conflict markers")
        path.write_bytes(data)
    cmd = ["git", "merge-file", "-p", "-L", "local", "-L", "base", "-L", "upstream"]
    result = subprocess.run([*cmd, *paths], capture_output=True)
    if result.stderr or not 0 <= result.returncode < 127:
        raise RuntimeError(result.stderr.decode())
    if not result.returncode:
        return result.stdout, result.stdout, [result.stdout], 0
    parts = re.split(rb"^<<<<<<< local\n(.*?)^=======\n(.*?)^>>>>>>> upstream\n", result.stdout, flags=re.M | re.S)
    count = result.returncode
    if len(parts) != 1 + count * 3:
        raise ValueError("incomplete Git conflict")
    groups = [[parts[0]]]
    for i in range(1, len(parts), 3):
        groups.extend(([parts[i], parts[i+1]], [parts[i+2]]))
    choices = sorted({b"".join(entries) for entries in product(*groups)})
    local, upstream = (subprocess.check_output([*cmd, side, *paths]) for side in ("--ours", "--theirs"))
    if local not in choices or upstream not in choices:
        raise ValueError("conflict enumeration differs from Git's built-in resolutions")
    return local, upstream, choices, count


def preparations(root, work, first):
    deltas = {"first_upstream": first["patch"]}
    for run, (digest, _) in HASHES.items():
        raw = (root / f"{run}-{KEYS[0]}.traj.json").read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError("unrecognized submission")
        deltas[run] = json.loads(raw)["info"]["submission"]
    files = sorted({p for delta in deltas.values() for p in re.findall(r"^\+\+\+ b/(src/\S+)$", delta, re.M)})
    project = work / "old"
    extract(root, first["base_commit"], project, "bat")
    states = {}
    for name, delta in deltas.items():
        patch(project, delta)
        states[name] = read_sources(project, files)
        patch(project, delta, reverse=True)
    return files, states


def lineage(repo, work, stages, files, first_states):
    start, finish = stages
    chain = git(repo, "rev-list", "--first-parent", "--reverse", start + ".." + finish).decode().splitlines()
    if not chain or git(repo, "rev-parse", chain[0] + "^1").decode().strip() != start or chain[-1] != finish:
        raise ValueError("endpoints are not on a single first-parent chain")
    relevant = git(repo, "rev-list", "--first-parent", "--reverse", start + ".." + finish,
                   "--", *files).decode().splitlines()
    relevant_set = set(relevant)
    if [c for c in chain if c in relevant_set] != relevant:
        raise ValueError("unexpected path history")
    before = tuple(git(repo, "show", start + ":" + p) for p in files)
    states = {name: {source} for name, source in first_states.items()}
    fixed = {name: (source, source) for name, source in first_states.items()}
    events = {name: [] for name in states}
    for commit in relevant:
        after = tuple(git(repo, "show", commit + ":" + p) for p in files)
        cache = {}
        for name, candidates in states.items():
            generated, conflicts = set(), set()
            for sources in candidates:
                choices = []
                for i, source in enumerate(sources):
                    key = (i, source)
                    if key not in cache:
                        cache[key] = alternatives(work, source, before[i], after[i])
                    _, _, versions, hunks = cache[key]
                    if hunks:
                        conflicts.add(files[i])
                    choices.append(versions)
                generated.update(product(*choices))
            if conflicts or (after in generated and before not in candidates):
                events[name].append(dict(commit=commit, conflicts=sorted(conflicts), sources=len(generated),
                                         includes_upstream=after in generated))
            fixed[name] = tuple(tuple(cache[i, data][side] for i, data in enumerate(source))
                                for side, source in enumerate(fixed[name]))
            if not generated.issuperset(fixed[name]):
                raise ValueError("fixed-side resolution missing from candidate set")
            states[name] = generated
        before = after
    if before != tuple(git(repo, "show", finish + ":" + p) for p in files):
        raise ValueError("incomplete file history")
    return states, fixed, events, len(chain), len(relevant)


def write_sources(project, files, sources):
    for name, contents in zip(files, sources, strict=True):
        (project / name).write_bytes(contents)


def read_sources(project, files):
    return tuple((project / name).read_bytes() for name in files)


def remove_relations(relations_to_remove):
    for path in {p for p, _, _ in relations_to_remove}:
        text = path.read_text()
        spans = sorted(((start, end) for p, start, end in relations_to_remove if p == path), reverse=True)
        for start, end in spans:
            text = text[:start] + text[end:]
        path.write_text(text)


def fingerprint(sources):
    digest = sha256()
    for data in sources:
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def error_codes(messages):
    return sorted({(m["code"] or {}).get("code", m["message"]) for m in messages})


def grade(project, task, env, work, cases, reference, suites, requirements):
    binary = build(project)
    # Only the earlier checks, pre-existing tests and reported issue are
    # available for selecting candidates. The official test patch grades later.
    result = dict(saved_checks=run_checks(binary, project, work, suites),
                  requirements={name: observe(binary, env, work, case)[0] == wanted
                                for name, (case, wanted) in requirements.items()})
    result["official"] = official_tests(project, task)
    try:
        observed = output_record(binary, env, work, cases)
    except subprocess.CalledProcessError as error:
        result["exit_failure"] = dict(args=error.cmd[1:], code=error.returncode)
    else:
        result["correct"] = sum(a == b for a, b in zip(observed, reference, strict=True))
        result["output_sha256"] = sha256(observed.encode()).hexdigest()
    return result


def run(root, repo, literal_only=False):
    tasks = {t["row"]["instance_id"]: t["row"] for t in json.loads((root / "bat-tasks.json").read_text())["rows"]}
    first, follow = (tasks[key] for key in KEYS)
    stages = [task["base_commit"] for task in (first, follow)]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        files, initial = preparations(root, work, first)
        suites, costs = saved_checks(root)
        old = work / "old"
        for name in suites:
            write_sources(old, files, initial[name])
            if not all(run_checks(build(old), old, work, {name: suites[name]})[name]):
                raise ValueError("reconstructed check differs from original success")
        states, fixed, events, count, touched = lineage(repo, work, stages, files, initial)
        project = work / "later"
        extract(root, stages[1], project, "bat")
        upstream = read_sources(project, files)
        calibration = scenarios()
        requirements = {name: (calibration[index], bool(value))
                        for name, (index, value) in historical_tests(project, calibration).items()}
        requirements["reported_issue"] = ((("--paging=never", "--plain"), 0, True), False)
        good = work / "reported-good"
        extract(root, GOOD, good, "bat")
        spellings = ["--paging=never", "--plain"]
        good_edges = relations(good, argument_ids(good, spellings))
        patch(project, follow["test_patch"])
        env = probe_environment(work)
        reference = json.loads((MEASUREMENTS / "bat-paging.json").read_text())["records"][KEYS[1]]["states"]["upstream"]["observations"]
        extra = json.loads((MEASUREMENTS / "bat-paging-history.json").read_text())["additional_observations"]["graded"]
        cases = scenarios() + additional_cases()
        scores, graded, witnesses = {}, {}, {}
        rules = historical_substitutions(repo, *stages, files)
        if literal_only:
            rules = {key: value for key, value in rules.items() if not key[1].endswith(b"()")}
        # Verify the toolchain and the later base before grading merged source.
        build(project)
        for source in sorted(set.union(*states.values())):
            write_sources(project, files, source)
            errors = diagnostics(project)
            key = fingerprint(source)
            result = dict(initial_errors=error_codes(errors))
            errors, edits = repair(project, rules, errors, files)
            result["substitutions"] = sorted({before + " → " + after for before, after, _ in edits})
            for before, after, commits in edits:
                witnesses[before + " → " + after] = sorted(set(commits) | set(witnesses.get(before + " → " + after, [])))
            if errors:
                result["remaining_errors"] = error_codes(errors)
            else:
                # Compare the carried program to one change inferred from the
                # reported good release. All other source and history stay fixed.
                current = relations(project, argument_ids(project, spellings))
                removed = sorted(current.keys() - good_edges.keys())
                result["removed_in_comparison"] = removed
                for label in ("compiled", "without_new_relations"):
                    if label == "without_new_relations":
                        remove_relations([current[k] for k in removed])
                    repaired = fingerprint(read_sources(project, files))
                    if repaired not in graded:
                        graded[repaired] = grade(project, follow, env, work, cases, reference + extra,
                                                 suites, requirements)
                    result[label] = repaired
            scores[key] = result
        write_sources(project, files, upstream)
        patch(project, follow["patch"])
        positive = run_checks(build(project), project, work, suites)
        if not all(all(verdicts) for verdicts in positive.values()):
            raise ValueError("the later accepted behavior disagrees with an inherited check")
        return dict(revisions=stages, commits=count, path_commits=touched, files=files, events=events,
                    cost=costs, saved_checks=suites, upstream_fix_passes_saved_checks=positive,
                    endpoints={n: sorted(map(fingerprint, group)) for n, group in states.items()},
                    fixed={n: dict(zip(("local", "upstream"), map(fingerprint, pair), strict=True))
                           for n, pair in fixed.items()},
                    upstream=fingerprint(upstream), scores=scores, compiled=graded,
                    evidence=witnesses, cases=len(cases))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("history", type=Path)
    parser.add_argument("--literal-only", action="store_true", help="exclude migrations of parameterless calls")
    args = parser.parse_args()
    print(json.dumps(run(args.root, args.history, args.literal_only), indent=2, sort_keys=True))
