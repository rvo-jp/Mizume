"""Fit a bounded native Rust guard to prior release answers and old public tests."""
import argparse
from itertools import combinations
import json
from pathlib import Path
import tempfile

from bat_paging import KEYS, build, observe, official_tests, probe, probe_environment, scenarios
from bat_paging_history import ANCESTOR, PRODUCT_FILE, additional_cases, ancestor, git, output_record
from maintenance_ci import MEASUREMENTS
from native_source import extract, patch

# Vocabulary supplied from the affected Rust consumer: two arguments, their
# parsed values and relative positions, and one existing action (disable paging).
COUNT = 'self.matches.get_count("plain")'
MODE = 'self.matches.get_one::<String>("paging").map(String::as_str)'
LAST = 'self.matches.indices_of("{}").and_then(Iterator::last)'
EXPRESSIONS = {
    "single_or_more": COUNT + " > 0",
    "double_or_more": COUNT + " > 1",
    "before": LAST.format("plain") + " < " + LAST.format("paging"),
    "after": LAST.format("plain") + " > " + LAST.format("paging"),
    **{mode: MODE + f' == Some("{mode}")' for mode in ("never", "auto", "always")},
}
ANCHOR = "        let mut syntax_mapping = SyntaxMapping::new();"


def replace_before(file, original, code):
    if original.count(ANCHOR) != 1:
        raise ValueError("unsupported consumer entry")
    file.write_text(original.replace(ANCHOR, code + "\n" + ANCHOR))


def inspect_inputs(project, env, work, cases, inputs):
    file = project / "src/bin/bat/app.rs"
    original = file.read_text()
    expressions = ", ".join(EXPRESSIONS.values())
    snippet = f"""
        std::fs::write(std::env::var_os("COCTRA_OBSERVATION").unwrap(),
            [{expressions}].iter().map(|v| if *v {{ "1" }} else {{ "0" }}).collect::<String>()).unwrap();"""
    replace_before(file, original, snippet)
    try:
        probe_binary = build(project)
        signals = {}
        side = work / "decisions"
        for i in sorted(inputs):
            side.unlink(missing_ok=True)
            paged, plain = observe(probe_binary, dict(env, COCTRA_OBSERVATION=str(side)), work, cases[i])
            bits = side.read_text()
            if set(bits) - {"0", "1"} or len(bits) != len(EXPRESSIONS):
                raise ValueError("incomplete observation")
            signals[i] = (2*paged + plain, {k for k, v in zip(EXPRESSIONS, bits, strict=True) if v == "1"})
        return signals
    finally:
        file.write_text(original)


def fits(signals, current, inherited):
    # The reported issue and surviving public tests are hard requirements.
    # A first-release answer may be revised only as an explicit alternative.
    choices = {}
    for size in range(4):
        for guard in combinations(EXPRESSIONS, size):
            required = set(guard)
            outputs = {i: observed & 1 if guard and required <= facts else observed
                       for i, (observed, facts) in signals.items()}
            if any((outputs[i] & mask) != want for i, mask, want in current):
                continue
            new_answers = tuple((i, outputs[i]) for i, want in sorted(inherited.items()) if outputs[i] != want)
            shortest = choices.setdefault(new_answers, [])
            if not shortest or len(shortest[0]) == size:
                shortest.append(guard)
    revisions = {frozenset(i for i, _ in changes) for changes in choices}
    return [dict(revisions=changes, guards=guards) for changes, guards in choices.items()
            if not any(other < {i for i, _ in changes} for other in revisions)]


def conflicts(signals, current, inherited):
    # Distinguish a restriction of the target operation (can only disable)
    # from a collision in the available observations. Keep one witness of each.
    impossible = next((i for i, want in inherited.items()
                       if want not in (signals[i][0], signals[i][0] & 1)), None)
    requirements = current + [(i, 3, v) for i, v in inherited.items()]
    collision = next(([i, j] for (i, mi, a), (j, mj, b) in combinations(requirements, 2)
                      if signals[i] == signals[j] and (a ^ b) & mi & mj), None)
    return dict(unreachable_action=impossible, indistinguishable_inputs=collision)


def study(root, repo):
    history = json.loads((MEASUREMENTS / "bat-paging-history.json").read_text())
    cases = scenarios()
    key = KEYS[1]
    task, = [r["row"] for r in json.loads((root / "bat-tasks.json").read_text())["rows"] if r["row"]["instance_id"] == key]
    base = task["base_commit"]
    if base != history["base"] or not ancestor(repo, ANCESTOR, base):
        raise ValueError("prior history mismatch")
    prior = json.loads((MEASUREMENTS / "bat-paging.json").read_text())["records"][KEYS[0]]["states"]
    submitted = json.loads((MEASUREMENTS / "bat-paging-controls.json").read_text())["states"][KEYS[0]]
    oracles = {"first_upstream": prior["upstream"]["observations"], "first_help": prior["from_help"]["observations"],
               **{k: v["native"]["observations"] for k, v in submitted.items()}}
    questions = [i for g in history["repetition_and_mode"]["groups"].values() for i in g["questions"]]
    old = [(i, 2, 2*paged) for i, paged in history["constraints"].values()]
    native, answers, witnesses = {}, {}, {}
    delta = git(repo, "diff", ANCESTOR + "^", ANCESTOR, "--", PRODUCT_FILE) + "\n"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        project = work / "bat"
        extract(root, base, project, "bat")
        patch(project, delta, reverse=True)
        env = probe_environment(work)
        signals = inspect_inputs(project, env, work, cases, set(questions) | {i for i, _, _ in old})
        inverse = history["historical_native"]["inverse"]["observations"]
        if any(s[0] != int(inverse[i]) for i, s in signals.items()):
            raise ValueError("instrumentation changed old output")
        old_observations = {i: (v, bits - {"before", "after"}) for i, (v, bits) in signals.items()}
        old_collision = conflicts(old_observations, old, {})["indistinguishable_inputs"]
        for name, recorded in oracles.items():
            inherited = {i: int(recorded[i]) for i in questions}
            answers[name] = fits(signals, old, inherited)
            witnesses[name] = conflicts(signals, old, inherited)
        # Grading patches and post-change outputs enter only after all fits.
        patch(project, task["test_patch"])
        ref = json.loads((MEASUREMENTS / "bat-paging.json").read_text())["records"][key]["states"]["upstream"]["observations"]
        extra = history["additional_observations"]["graded"]
        file = project / "src/bin/bat/app.rs"
        original = file.read_text()
        for guard in sorted({g for options in answers.values() for option in options for g in option["guards"]}):
            if guard:
                expr = " && ".join(EXPRESSIONS[n] for n in guard)
                replace_before(file, original, f"        let paging_mode = if {expr} {{ PagingMode::Never }} else {{ paging_mode }};")
            else:
                file.write_text(original)
            binary = build(project)
            all_outputs = probe(binary, env, work, cases)["observations"]
            extra_outputs = output_record(binary, env, work, additional_cases())
            native[" + ".join(guard) or "no_change"] = dict(
                official=official_tests(project, task),
                upstream_mismatches=[i for i, (a, b) in enumerate(zip(all_outputs, ref, strict=True)) if a != b],
                additional_mismatches=[i for i, (a, b) in enumerate(zip(extra_outputs, extra, strict=True)) if a != b])
    return dict(questions=questions, signals={i: [v, sorted(bits)] for i, (v, bits) in signals.items()},
                without_argument_order=old_collision, fits=answers, conflicts=witnesses, native=native)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("git_history", type=Path)
    args = cli.parse_args()
    print(json.dumps(study(args.root, args.git_history), indent=2, sort_keys=True))
