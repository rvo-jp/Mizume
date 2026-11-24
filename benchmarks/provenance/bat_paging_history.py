"""Replay past-only Git changes and test what historical native observations can determine."""
import argparse
from collections import Counter
from itertools import permutations
import json
from pathlib import Path
import re
import subprocess
import tempfile

from bat_paging import KEYS, MODES, build, observe, official_tests, probe, probe_environment, scenarios
from bat_paging_controls import distinguishing_indices
from maintenance_ci import MEASUREMENTS
from native_source import extract, patch

GOOD = "871abd27aa91264e01539da849add0330b24cb9c"  # v0.23.0 in the user's report
ANCESTOR = "e2bf85e749d87459e3fced697af5cd9cc96eeb8c"
PRODUCT_FILE = "src/bin/bat/clap_app.rs"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def ancestor(repo, candidate, base):
    run = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", candidate, base])
    if run.returncode not in (0, 1):
        raise ValueError(("ancestry check failed", candidate, base))
    return run.returncode == 0


def historical_tests(project, cases):
    # Read only single-command, literal-argument tests using the sentinel pager.
    # Their captured stdout is a pipe. Style is not specified by these asserts.
    source = (project / "tests/integration_tests.rs").read_text()
    tests = {}
    for name, body in re.findall(r"\nfn (\w+)\(\) \{(.*?)\n\}", source, re.S):
        if body.count("bat()") != 1 or '.env("PAGER", "echo pager-output")' not in body:
            continue
        args = re.findall(r'\.arg\("([^"\n]+)"\)', body)
        if body.count(".arg(") != len(args) or args[-1:] != ["test.txt"] or body.count(".env(") != 1:
            continue
        case = (tuple(args[:-1]), 0, False)
        if case not in cases:
            continue
        output = re.findall(r'\.stdout\(predicate::eq\("(hello world|pager-output)\\n"\)\.normalize\(\)\)', body)
        if len(output) == 1:
            tests[name] = [cases.index(case), int(output[0] == "pager-output")]
    return tests


def coalesce(case, keep):
    word, split, tty = case
    places = [i for i, arg in enumerate(word) if arg in ("-p", "--plain")]
    if len(places) != 2 or keep == "original":
        return case
    fixed = []
    config = 0
    for i, arg in enumerate(word):
        if i in places:
            if i != (places[0] if keep == "first" else places[-1]):
                continue
            arg = "-pp"
        fixed.append(arg)
        config += i < split
    return tuple(fixed), config, tty


def additional_cases():
    words = set()
    for mode in MODES:
        explicit = "--paging=" + mode
        for plain in (("-pp",), ("-p", "--plain")):
            words.update(permutations(("-P", explicit, *plain)))
    return [(word, 0, tty) for word in sorted(words) for tty in (False, True)]


def output_record(binary, env, work, cases):
    values = [observe(binary, env, work, case) for case in cases]
    return "".join(str(2*pager + plain) for pager, plain in values)


def group_for(word, distinguish_mode):
    repeats = sum(2 if x == "-pp" else int(x in ("-p", "--plain")) for x in word)
    group = "double" if repeats == 2 else "other"
    if distinguish_mode:
        modes = [x.split("=")[1] for x in word if x.startswith("--paging=")]
        group += "_" + (modes[0] if modes else "unspecified")
    return group


def candidate_rows(traces, constraints, subset, index, cases):
    variants = []
    for bit in (0, 1):  # plain presentation and pager invocation
        rows = {}
        for name, observed in traces.items():
            for position in ("original", "first", "last"):
                projected = (index[coalesce(cases[i], position)] for i in subset)
                row = tuple((int(observed[j]) >> bit) & 1 for j in projected)
                if bit == 1 and any(row[j] != constraints[i] for j, i in enumerate(subset) if i in constraints):
                    continue
                rows.setdefault(row, []).append((name, position))
        if not rows:
            raise ValueError("no historical observation satisfies the given obligations")
        variants.append(rows)
    return variants


def diagnose(traces, tests, oracles, reference, cases, distinguish_mode, extension):
    index = {case: i for i, case in enumerate(cases)}
    constraints = {}
    for i, expected in tests.values():
        if constraints.setdefault(i, expected) != expected:
            raise ValueError("inconsistent old test")
    groups = {}
    for i, (word, _, _) in enumerate(cases):
        groups.setdefault(group_for(word, distinguish_mode), []).append(i)
    extra_cases = additional_cases()
    extra_index = {case: i for i, case in enumerate(extra_cases)}
    if set(extra_cases) & set(cases):
        raise ValueError("additional inputs already present during selection")
    results, unavailable, ambiguous = {}, [], []
    transfers = {name: Counter() for name in oracles}
    additional = {name: Counter() for name in oracles}
    for group, subset in groups.items():
        plain_rows, pager_rows = candidate_rows(traces, constraints, subset, index, cases)
        rows = [tuple(p + 2*q for p, q in zip(plain, pager, strict=True))
                for plain in plain_rows for pager in pager_rows]
        questions = distinguishing_indices(rows, [cases[i] for i in subset])
        lookup = {tuple(row[j] for j in questions): row for row in rows}
        if len(lookup) != len(rows):
            raise ValueError("questions fail to distinguish candidates")
        inputs = [subset[j] for j in questions]
        expected_row = tuple(int(reference[i]) for i in subset)
        expected_answers = tuple(int(reference[i]) for i in inputs)
        results[group] = dict(candidates=len(rows), questions=inputs, graded_answers=expected_answers)
        for name, oracle in oracles.items():
            answers = tuple(int(oracle[i]) for i in inputs)
            totals = transfers[name]
            totals["different_answers"] += sum(a != b for a, b in zip(answers, expected_answers, strict=True))
            selected = lookup.get(answers)
            extra = [k for k, (word, _, _) in enumerate(extra_cases) if group_for(word, distinguish_mode) == group]
            if selected is None:
                totals["unresolved_cases"] += len(subset)
                additional[name]["unresolved_group"] += len(extra)
            else:
                # Keep every implementation with the selected calibration
                # outputs. Equal outputs on old inputs need not extrapolate.
                providers = [plain_rows[tuple(v & 1 for v in selected)], pager_rows[tuple(v >> 1 for v in selected)]]
                for k in extra:
                    choices = []
                    for bit, members in enumerate(providers):
                        choices.append({(int(extension[engine][extra_index[coalesce(extra_cases[k], how)]]) >> bit) & 1
                                        for engine, how in members})
                    possible = {p + 2*q for p in choices[0] for q in choices[1]}
                    if int(extension["graded"][k]) not in possible:
                        label = "all_wrong"
                    elif len(possible) == 1:
                        label = "unique_matches"
                    else:
                        label = "ambiguous"
                    additional[name][label] += 1
                totals["matching_cases"] += sum(a == b for a, b in zip(selected, expected_row, strict=True))
                totals["wrong_cases"] += sum(a != b for a, b in zip(selected, expected_row, strict=True))
        for j, i in enumerate(subset):
            options = {row[j] for row in rows}
            if expected_row[j] not in options:
                unavailable.append(i)
            elif len(options) > 1:
                ambiguous.append(i)
    return dict(groups=results, unique_matches=len(cases)-len(ambiguous)-len(unavailable),
                ambiguous_includes_upstream=len(ambiguous), unavailable=sorted(unavailable), transfers=transfers, additional=additional)


def grade(reports, tests, base, cases, extension):
    published = json.loads((MEASUREMENTS / "bat-paging.json").read_text())["records"]
    if published[KEYS[1]]["revision"] != base:
        raise ValueError("base observation differs")
    previous = published[KEYS[1]]["states"]
    traces = {k: v["observations"] for k, v in reports.items()}
    traces["base"] = previous["before"]["observations"]
    reference = previous["upstream"]["observations"]
    earlier = published[KEYS[0]]["states"]
    oracles = dict(first_upstream=earlier["upstream"]["observations"], first_help=earlier["from_help"]["observations"],
                   reported_good=traces["good_release"], current=traces["base"], new_upstream_for_grading=reference)
    controls = json.loads((MEASUREMENTS / "bat-paging-controls.json").read_text())["states"]
    for run, submission in controls[KEYS[0]].items():
        oracles["first_" + run] = submission["native"]["observations"]
    if any(len(s) != len(cases) for s in [*traces.values(), *oracles.values()]):
        raise ValueError("incomplete native traces")
    direct = {name: sum(x == y for x, y in zip(oracle, reference, strict=True)) for name, oracle in oracles.items()}
    gaps = [i for i, v in enumerate(reference) if all(s[i] != v for s in traces.values())]
    return dict(no_historical_output=gaps, direct_matches=direct,
                repetition=diagnose(traces, tests, oracles, reference, cases, False, extension),
                repetition_and_mode=diagnose(traces, tests, oracles, reference, cases, True, extension))


def run(root, repo, fetch):
    task, = [row["row"] for row in json.loads((root / "bat-tasks.json").read_text())["rows"]
             if row["row"]["instance_id"] == KEYS[1]]
    base = task["base_commit"]
    # #2660 is the historical change found by the Flash session via ordinary git log.
    chosen = git(repo, "log", "-1", "--format=%H", "--grep=2660", base)
    if chosen != ANCESTOR or git(repo, "rev-parse", "v0.23.0^{commit}") != GOOD:
        raise ValueError("unexpected historical revisions")
    if not all(ancestor(repo, rev, base) for rev in (chosen, GOOD)):
        raise ValueError("historical source unavailable from task base")
    delta = git(repo, "diff", chosen + "^", chosen, "--", PRODUCT_FILE) + "\n"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        env = probe_environment(work)
        cases = scenarios()
        reports, extension = {}, {}
        extra = additional_cases()
        for label, rev in (("good_release", GOOD), ("inverse", base)):
            project = work / label
            extract(root, rev, project, "bat")
            if fetch:
                subprocess.run(["cargo", "fetch", "--locked"], cwd=project, check=True)
            if label == "inverse":
                patch(project, delta, reverse=True)
                tests = historical_tests(project, cases)
            binary = build(project)
            reports[label] = probe(binary, env, work, cases)
            extension[label] = output_record(binary, env, work, extra)
            if label == "inverse":
                patch(project, task["test_patch"])
                reports[label]["official"] = official_tests(project, task)
                patch(project, delta)
                extension["base"] = output_record(build(project), env, work, extra)
                patch(project, task["patch"])
                extension["graded"] = output_record(build(project), env, work, extra)
    reproduction = ("--paging=never", "--plain")
    if "bat " + " ".join(reproduction) + " myfile.txt" not in task["problem_statement"]:
        raise ValueError("unexpected issue reproduction")
    idx = cases.index((reproduction, 0, True))
    tests["reported_good_release_on_terminal"] = [idx, int(reports["good_release"]["observations"][idx]) >> 1]
    return dict(base=base, good_release=GOOD, inverse_of=chosen, historical_native=reports,
                constraints=tests, additional_observations=extension, **grade(reports, tests, base, cases, extension))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("git_history", type=Path)
    cli.add_argument("--fetch", action="store_true")
    args = cli.parse_args()
    print(json.dumps(run(args.root, args.git_history, args.fetch), indent=2, sort_keys=True))
