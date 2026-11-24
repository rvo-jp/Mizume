"""Compare fresh recovery sessions on the same archived fault with and without six saved examples."""

import argparse
import hashlib
import json
import random
import shutil
import statistics
import tempfile
from pathlib import Path

from api_migration import ARTIFACTS, COMPARISON_MODEL, INPUTS, ROOT
from compare import launch, provenance, version
from migration_replay import archive, restore, source_directory, sources
from migration_report import is_digest
from migration_trials import migration_delivery, public_prompt
from public_migration import compilation_database, grade_public
from recovery_examples import ORIGIN, ORIGIN_SHA256, SOURCE_DIR, examples, fixture_path, handoffs, install, observe

AUDIT = ORIGIN.parent / "public-recovery-examples-4407bb6.jsonl"
AUDIT_SHA256 = "736f26882fb6d3ce15b661206c191dd855dec8dd93aeec88dc7c0069307efaee"
CASES = examples(200, 200)
EXPECTED = [case[-1] for case in CASES]
HINT = {
    "coctra": "Run the saved public examples with verify.",
    "rust": "Run the supplied public examples with cargo test --offline --test public_examples.",
    "cpp": "Run the supplied public examples with clang++ -std=c++20 -O2 -fwrapv -I. solution.cpp legacy.cpp "
           "adjustable.cpp tests/public_examples.cpp -o public-examples && ./public-examples.",
}
# Separate release builds of cf7610c and 19b79dc. Both must pass the same fixture/ABI checks.
REPAIR_BINARIES = {
    "before": "8d56ea18a64b0706a201ef88bd6bd7bfdff4857c21d589695ce2578330c11420",
    "after": "2904976dc657d931bc06dd2cf49a00b3dacaa2d0c53315a31104bdd22a11aec2",
}
EXAMPLE_TRIALS = ORIGIN.parent / "public-recovery-comparison-codex-6165431.jsonl"
METRICS = ("input_tokens", "output_tokens", "seconds", "tool_calls")


def conditions():
    rng = random.Random(0)
    for rep in range(1, 6):
        block = [(rep, arm, supplied) for arm in ARTIFACTS for supplied in (False, True)]
        rng.shuffle(block)
        yield from block


def schedule(repair):
    if not repair:
        for key in conditions():
            yield key, None
        return
    rng = random.Random(0)
    for rep in range(1, 6):
        block = [((rep, arm, True), condition) for arm, condition in (
            ("coctra", "before"), ("coctra", "after"), ("rust", "rust"), ("cpp", "cpp"))]
        rng.shuffle(block)
        yield from block


def pinned_binaries(binary, before, audit_hash):
    paths = {"after": binary.resolve()}
    required = {"after": audit_hash}
    if before is not None:
        paths["before"] = before.resolve()
        required = REPAIR_BINARIES
    if any(hashlib.sha256(path.read_bytes()).hexdigest() != required[name] for name, path in paths.items()):
        raise ValueError("recovery study binary differs from registration")
    return paths


def audited_inputs():
    origins = handoffs(ORIGIN)
    data = AUDIT.read_bytes()
    if hashlib.sha256(data).hexdigest() != AUDIT_SHA256:
        raise ValueError("saved-example audit differs from the registered audit")
    header, *rows = map(json.loads, data.splitlines())
    inputs = {}
    for row in rows:
        if row["stage"] == "fault":
            key = (row["repetition"], row["arm"])
            original = origins[key]["input_sha256"]
            if row["source_sha256"] != original:
                raise ValueError("example audit has a different faulty input")
            inputs[key + (False,)] = original
            inputs[key + (True,)] = row["with_examples_sha256"]
    return header["binary_sha256"], inputs


def fixture_contents(arm, files, identities):
    if arm != "coctra":
        return files.get(str(fixture_path(arm)))
    graph = json.loads(files[ARTIFACTS[arm]])
    return json.dumps([graph["nodes"].get(str(i)) for i, _ in identities], sort_keys=True)


def grade_submission(arm, root, binary, before, identities, supplied):
    checks = grade_public(arm, root, binary, 200, 200, "recovery")
    result = {"checks": checks}
    if supplied:
        after = sources(root, arm)
        result["examples_preserved"] = (fixture_contents(arm, before, identities)
                                        == fixture_contents(arm, after, identities))
        if result["examples_preserved"]:
            result["example_results"] = observe(arm, root, binary, CASES, identities)
    return result


def passed(row):
    checks = row.get("checks", {})
    required = {f"{variant}.{group}" for variant in ("ordinary", "substitute_old", "substitute_new")
                for group in ("legacy", "adjustable", "routes", "reserves")}
    return bool(row["session_sha256"] and row["agent_status"] == 0 and row["failure"] is None
                and row["within_token_budget"] and not row.get("grading_failure") and is_digest(row.get("output_sha256"))
                and set(checks) == required and all(isinstance(values, list) and len(values) == len(INPUTS)
                                                    and all(v is True for v in values)
                                                    for values in checks.values())
                and (not row["supplied"] or (row.get("examples_preserved") is True
                     and row.get("example_results") == EXPECTED))
                and (row["arm"] != "coctra" or (row["observed_only_coctra_tools"]
                     and any("committed_revision" in step for step in row["coctra_trace"]))))


def trial(args, key, inputs, tool, directory):
    rep, arm, supplied = key
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp).resolve() / "project"
        project.mkdir()
        restore(SOURCE_DIR, inputs[rep, arm, False], project)
        identities = install(arm, project, args.binary, CASES) if supplied else None
        before = sources(project, arm)
        initial = archive(directory, before)
        if initial != inputs[key]:
            raise ValueError("agent input differs from the independently observed faulty project")
        if arm == "cpp":
            compilation_database(project)
        delivery = migration_delivery(args, arm, tool, True)
        if supplied:
            delivery += " Preserve the six supplied public examples and their expected values. " + HINT[arm]
        row = launch(args, arm, project, public_prompt(arm, "recovery"), delivery=delivery, observe_commands=True)
        for step in row["coctra_trace"]:
            step.pop("tool_error", None)
        row.update(repetition=rep, arm=arm, supplied=supplied, input_sha256=initial,
                   origin_sha256=inputs[rep, arm, False], peak_context_tokens=None)
        # Capture the state even after a timeout. Run the evaluator on exactly the archived files.
        try:
            row["output_sha256"] = archive(directory, sources(project, arm))
            output = Path(tmp) / "submitted"
            output.mkdir()
            restore(directory, row["output_sha256"], output)
            row.update(grade_submission(arm, output, args.binary, before, identities, supplied))
        except (OSError, ValueError, KeyError) as error:
            row["grading_failure"] = type(error).__name__
        row["passed"] = passed(row)
        return row


def run(args):
    binary_hash, inputs = audited_inputs()
    args.seconds, args.token_budget, args.model = 180, 350_000, COMPARISON_MODEL
    repair = args.repair_baseline is not None
    paths = pinned_binaries(args.binary, args.repair_baseline, binary_hash)
    args.binary = paths["after"]
    environment = provenance(args)
    for name, path in (("rust_analyzer", args.rust_analyzer), ("clangd", args.clangd)):
        environment[name] = version([path, "--version"])
    original_env = json.loads(ORIGIN.read_bytes().splitlines()[0])["config"]["environment"]
    toolchain = [name for name in original_env if name not in ("commit", "coctra_sha256")]
    if (not all(environment.values())
            or any(environment.get(name) != original_env[name] for name in toolchain)):
        raise ValueError("registered binary and both language servers are required")
    config = {"origin_sha256": ORIGIN_SHA256, "audit_sha256": AUDIT_SHA256, "seed": 0, "model": args.model,
              "seconds_limit": args.seconds, "token_limit": args.token_budget, "environment": environment}
    if repair:
        summarize(EXAMPLE_TRIALS)
        config["repair_binaries"] = REPAIR_BINARIES
        config["example_trials_sha256"] = hashlib.sha256(EXAMPLE_TRIALS.read_bytes()).hexdigest()
    with args.report.open("x") as report, tempfile.TemporaryDirectory() as tmp:
        directory = source_directory(args.report)
        directory.mkdir(exist_ok=True)
        tool = Path(tmp) / "lsp_query.py"
        shutil.copyfile(ROOT / "benchmarks/lsp_query.py", tool)
        print(json.dumps({"config": config}), file=report, flush=True)
        for key, condition in schedule(repair):
            print(*key, condition, flush=True)
            args.binary = paths["before" if condition == "before" else "after"]
            row = trial(args, key, inputs, tool, directory)
            if repair:
                row.update(condition=condition, binary_sha256=REPAIR_BINARIES["before" if condition == "before" else "after"])
            print(json.dumps(row), file=report, flush=True)


def repair_usage(row):
    trace = row["coctra_trace"]
    receipts = [(i, step["literal_repair"]) for i, step in enumerate(trace) if "literal_repair" in step]
    return {
        "repetition": row["repetition"], "passed": row["passed"],
        "attempts": sum(bool(step.get("requested_literal_repair")) for step in trace),
        "receipts": [receipt for _, receipt in receipts],
        "other_commits": sum("committed_revision" in step and "literal_repair" not in step for step in trace),
        "queries_after_last_repair": (sum(step["tool"] in ("verify", "overview", "nodes", "describe")
                                          for step in trace[receipts[-1][0] + 1:]) if receipts else None),
    }


GRADE_FIELDS = ("checks", "examples_preserved", "example_results", "grading_failure")


def reassess(row, evidence):
    for key in ("arm", "repetition", "supplied", "input_sha256", "output_sha256", "condition", "binary_sha256"):
        if evidence.get(key) != row.get(key):
            raise ValueError("separate grade does not match the recorded trial")
    revised = {k: v for k, v in row.items() if k not in GRADE_FIELDS}
    revised.update({k: evidence[k] for k in GRADE_FIELDS if k in evidence})
    revised["passed"] = passed(revised)
    return revised


def summarize(report, grades=None):
    binary_hash, inputs = audited_inputs()
    header, *rows = map(json.loads, report.read_bytes().splitlines())
    config = header["config"]
    repair = "repair_binaries" in config
    if repair:
        if (config["repair_binaries"] != REPAIR_BINARIES or config["example_trials_sha256"]
                != hashlib.sha256(EXAMPLE_TRIALS.read_bytes()).hexdigest()):
            raise ValueError("repair study configuration differs from registration")
        binary_hash = REPAIR_BINARIES["after"]
    if (config["origin_sha256"], config["audit_sha256"], config["model"], config["seed"],
        config["token_limit"], config["seconds_limit"], config["environment"]["coctra_sha256"]) != (
            ORIGIN_SHA256, AUDIT_SHA256, COMPARISON_MODEL, 0, 350_000, 180, binary_hash):
        raise ValueError("comparison configuration differs from the registered study")
    prior = [json.loads(line) for line in ORIGIN.read_bytes().splitlines()[1:]]
    if repair:
        prior.extend(map(json.loads, EXAMPLE_TRIALS.read_bytes().splitlines()[1:]))
        reference = json.loads(EXAMPLE_TRIALS.read_bytes().splitlines()[0])["config"]["environment"]
        if any(config["environment"].get(k) != v for k, v in reference.items()
               if k not in ("commit", "coctra_sha256")):
            raise ValueError("repair study toolchain changed")
    sessions = {r["session_sha256"] for r in prior}
    alternatives = iter(map(json.loads, grades.read_bytes().splitlines())) if grades else None
    groups = {}
    for (key, condition), row in zip(schedule(repair), rows, strict=True):
        if repair and (row["condition"] != condition or row["binary_sha256"]
                       != REPAIR_BINARIES["before" if condition == "before" else "after"]):
            raise ValueError("incorrect repair study condition or binary")
        rep, arm, supplied = key
        if ((row["repetition"], row["arm"], row["supplied"]) != key or type(row["supplied"]) is not bool
                or row["input_sha256"] != inputs[key] or row["origin_sha256"] != inputs[rep, arm, False]):
            raise ValueError("unexpected condition or starting project")
        session = row["session_sha256"]
        if session is not None:
            if not is_digest(session) or session in sessions:
                raise ValueError("missing or repeated session identity")
            sessions.add(session)
        usage = [row[k] for k in ("input_tokens", "output_tokens")]
        if any(n is not None and (type(n) is not int or n < 0) for n in usage):
            raise ValueError("invalid token measurement")
        within = None if None in usage else sum(usage) <= config["token_limit"]
        if row["within_token_budget"] is not within or row["passed"] is not passed(row):
            raise ValueError("recorded verdict differs from evidence")
        if alternatives is not None:
            row = reassess(row, next(alternatives, {}))
        groups.setdefault((arm, condition if repair else supplied), []).append(row)
    if alternatives is not None and next(alternatives, None) is not None:
        raise ValueError("unexpected extra grade")
    results, deltas, ratios = {}, {}, {}
    for (arm, condition), members in groups.items():
        ok = [r for r in members if r["passed"]]
        results.setdefault(arm, {})[condition] = {
            "completed": len(ok), "observed_input_all_attempts": sum(r["input_tokens"] or 0 for r in members),
            "missing_input_usage": sum(r["input_tokens"] is None for r in members),
            "median": {k: statistics.median(r[k] for r in ok) for k in METRICS} if len(ok) == 5 else None,
        }
    if repair:
        before, after = (groups["coctra", c] for c in ("before", "after"))
        if all(row["passed"] for row in before + after):
            deltas["coctra"] = [b["input_tokens"] - a["input_tokens"] for a, b in zip(before, after, strict=True)]
        graph = results["coctra"]["after"]["median"]
        ratios = {arm: graph["input_tokens"] / baseline["input_tokens"] for arm in ("rust", "cpp")
                  if graph and (baseline := results[arm][arm]["median"])}
        return {"conditions": results, "paired_input_change": deltas, "coctra_input_ratio": ratios,
                "usage": [repair_usage(row) for row in after]}
    for arm in ARTIFACTS:
        if all(results[arm][s]["completed"] == 5 for s in (False, True)):
            deltas[arm] = [b["input_tokens"] - a["input_tokens"]
                           for a, b in zip(groups[arm, False], groups[arm, True], strict=True)]
    for supplied in (False, True):
        graph = results["coctra"][supplied]["median"]
        ratios[supplied] = {arm: graph["input_tokens"] / other["input_tokens"]
                            for arm in ("rust", "cpp") if graph and (other := results[arm][supplied]["median"])}
    return {"conditions": results, "paired_input_change": deltas, "coctra_input_ratio": ratios}


def check_repair_receipts(row, before, final):
    evidence = []
    for step in row["coctra_trace"]:
        if "literal_repair" not in step:
            continue
        receipt = step["literal_repair"]
        revision = step["committed_revision"]
        if not before["revision"] < revision <= final["revision"]:
            raise ValueError("repair receipt outside archived revisions")
        base_matches = revision == before["revision"] + 1
        final_matches = revision == final["revision"]
        node = str(receipt["literal"])
        for match, graph, value in ((base_matches, before, "previous"), (final_matches, final, "value")):
            if match and graph["nodes"].get(node) != {"kind": "i32", "value": receipt[value]}:
                raise ValueError("repair receipt differs from archived literal")
        if base_matches and final_matches:
            expected = {**before, "revision": revision, "nodes": {**before["nodes"], node: final["nodes"][node]}}
            if final != expected:
                raise ValueError("single repair changed unrelated graph state")
        evidence.append({"committed_revision": revision, "before_observed": base_matches,
                         "after_observed": final_matches})
    return evidence


def regrade(report, binary, directory, before_binary=None, compare_grader=False):
    summarize(report)
    config, *rows = map(json.loads, report.read_bytes().splitlines())
    if ("repair_binaries" in config["config"]) != (before_binary is not None):
        raise ValueError("supply both binaries only for the repair study")
    paths = pinned_binaries(binary, before_binary, config["config"]["environment"]["coctra_sha256"])
    for row in rows:
        arm, supplied = row["arm"], row["supplied"]
        binary = paths["before" if row.get("condition") == "before" else "after"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            base, submitted = root / "base", root / "submitted"
            base.mkdir()
            restore(SOURCE_DIR, row["origin_sha256"], base)
            ids = install(arm, base, binary, CASES) if supplied else None
            before = sources(base, arm)
            # Restore the actual initial archive too, including conditions with no added examples.
            restore(directory, row["input_sha256"], submitted)
            if sources(submitted, arm) != before:
                raise ValueError("archived start differs from the registered handoff")
            evidence = {}
            if row.get("output_sha256"):
                project = root / "final"
                restore(directory, row["output_sha256"], project)
                try:
                    evidence = grade_submission(arm, project, binary, before, ids, supplied)
                except (OSError, ValueError, KeyError) as error:
                    evidence["grading_failure"] = type(error).__name__
                if row.get("condition") == "after" and "grading_failure" not in evidence:
                    artifact = ARTIFACTS["coctra"]
                    evidence["repair_receipts"] = check_repair_receipts(
                        row, json.loads(before[artifact]), json.loads((project / artifact).read_bytes()))
            else:
                evidence["submission_unavailable"] = True
            changed = [k for k in GRADE_FIELDS if evidence.get(k) != row.get(k)]
            if compare_grader:
                evidence.update(changed_fields=changed, recorded_passed=row["passed"])
            elif row.get("output_sha256") and changed:
                raise ValueError("independent observations differ from recorded grade")
            yield {**{k: row[k] for k in ("repetition", "arm", "supplied", "input_sha256")},
                   **{k: row[k] for k in ("condition", "binary_sha256") if k in row},
                   "output_sha256": row.get("output_sha256"), **evidence}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    runner = sub.add_parser("run")
    runner.add_argument("report", type=Path)
    runner.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    runner.add_argument("--codex", default="codex")
    runner.add_argument("--rust-analyzer", required=True)
    runner.add_argument("--clangd", default="clangd")
    summary = sub.add_parser("summarize")
    summary.add_argument("report", type=Path)
    summary.add_argument("--grades", type=Path, help="calculate a separate verdict using ordered replay evidence")
    replay = sub.add_parser("regrade")
    replay.add_argument("report", type=Path)
    replay.add_argument("--sources", type=Path)
    replay.add_argument("--compare-grader", action="store_true", help="retain differences from the recorded grader")
    replay.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    for command in (runner, replay):
        command.add_argument("--repair-baseline", type=Path,
                             help="study the pre-repair release against --binary with saved examples in every arm")
    args = parser.parse_args()
    if args.command == "run":
        run(args)
    elif args.command == "regrade":
        for evidence in regrade(args.report, args.binary.resolve(), args.sources or source_directory(args.report),
                                args.repair_baseline, args.compare_grader):
            print(json.dumps(evidence), flush=True)
    else:
        print(json.dumps(summarize(args.report, args.grades), indent=2))


if __name__ == "__main__":
    main()
