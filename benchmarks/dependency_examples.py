"""Install public dependency probes and replay the complete 200/0 migration and recovery cohort."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

from api_migration import ARTIFACTS, GraphEdits, ROOT, inspect_solution, run, submit
from dependency_client import VARIANTS
from migration_replay import digest, restore, sources
from migration_report import summarize
from public_migration import function, replace_boundary, wrap
from recovery_examples import SOURCE_DIR, fixture_path, parse_observations, write_text_examples

ORIGIN = SOURCE_DIR.parent / "public-migration-comparison-codex-24beab7-200-0.jsonl"
ORIGIN_HASH = "f622a3f899e81ee79a1c1bc98cf6d56d6aa4382dbd12202fbb00a5fcb0986761"
DRIVER = Path("tests/check_dependencies.py")


def examples(callers):
    groups = {}
    for variant in VARIANTS:
        cases = []
        for offset in (None, 0, callers - 1):
            if offset is None and variant == "substitute_old":
                continue
            module, name = ("rates", "fee") if offset is None else ("routes", f"route_{offset:04d}")
            for n in (17, 2**31 - 1):
                argument = wrap(n + (offset or 0))
                wanted = wrap(3 - argument if variant == "substitute_new" else argument + 3)
                cases.append((module, name, [n], wanted))
        groups[variant] = cases
    return groups


def install_graph(project, binary, groups):
    source = project / ARTIFACTS["coctra"]
    graph, names = inspect_solution(binary, source)
    edit = GraphEdits(graph["revision"], graph["next_id"])
    n, = edit.parameters(("n",))
    old = edit.function("legacy_double", [n], edit.binary("add", edit.read(n), edit.integer(11)))
    n, delta = edit.parameters(("n", "delta"))
    new = edit.function("adjustable_double", [n, delta], edit.binary("subtract", edit.read(delta), edit.read(n)))
    edit.node("module", name="dependency_examples", functions=[old, new], exports=[])
    contexts = {"substitute_old": {"function": function(names, "rates", "fee"), "replacement": old},
                "substitute_new": {"function": function(names, "rates", "fee_with_delta"), "replacement": new}}
    ids = {}
    for variant, cases in groups.items():
        context = contexts.get(variant)
        ids[variant] = []
        for module, name, args, wanted in cases:
            target = function(names, module, name)
            requirement = edit.node("requirement", statement=f"Check {module}::{name} ({variant})", targets=[target],
                                    inputs=args, expected_result=wanted, **({"substitute":context} if context else {}))
            ids[variant].append((requirement, target, context))
    edit.commit(binary, source)
    return ids


def install(arm, project, binary, groups):
    if arm == "coctra":
        return install_graph(project, binary, groups)
    for variant, cases in groups.items():
        directory = project / "tests/dependency" / variant
        write_text_examples(directory / fixture_path(arm).name, arm, cases)
        replace_boundary(arm, directory, binary, variant)
    with (project / DRIVER).open("xb") as out:
        out.write((ROOT / "benchmarks/dependency_client.py").read_bytes())


def observed(arm, project, binary, groups, ids):
    observations = {}
    if arm == "coctra":
        report, = submit(binary, project / ARTIFACTS[arm], [{"op":"verify"}])
        by_id = {c["requirement"]: c for c in report["function_checks"]}
        for variant, cases in groups.items():
            observations[variant] = []
            for (req, target, context), (_, _, _, wanted) in zip(ids[variant], cases, strict=True):
                c = by_id[req]
                if (c["function"] != target or c.get("substitute") != context or c["expected"] != wanted
                        or type(c["actual"]) is not int or c["execution"] != {"status":"exited","code":0}
                        or c["passed"] != (wanted == c["actual"])):
                    raise ValueError("invalid graph observation")
                observations[variant].append(c["actual"])
    else:
        for variant, cases in groups.items():
            code, out, err, _ = run([sys.executable, project / DRIVER, "--variant", variant], project, 90)
            observations[variant] = parse_observations(cases, code, out, err, arm)
    return observations


def registered_handoffs():
    data = ORIGIN.read_bytes()
    if hashlib.sha256(data).hexdigest() != ORIGIN_HASH:
        raise ValueError("source cohort differs from the registered study")
    header, *rows = map(json.loads, data.splitlines())
    summarize(header["config"], rows)
    return [r for r in rows if r["phase"] == "recovery"]


STAGES = {"migration": "handoff_sha256", "fault": "input_sha256", "recovery": "output_sha256"}


def replay(binary):
    rows = registered_handoffs()
    groups = examples(200)
    yield {"origin_sha256": ORIGIN_HASH, "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
           "public_driver_sha256": hashlib.sha256((ROOT / "benchmarks/dependency_client.py").read_bytes()).hexdigest(),
           "examples": groups}
    for row in rows:
        for stage, field in STAGES.items():
            arm = row["arm"]
            key = row[field]
            with tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp).resolve()
                restore(SOURCE_DIR, key, project)
                before = sources(project, arm)
                ids = install(arm, project, binary, groups)
                after = sources(project, arm)
                actual = observed(arm, project, binary, groups, ids)
                if sources(project, arm) != after:
                    raise ValueError("running dependency examples changed the submission")
                mismatches = {mode:[i for i,(v,c) in enumerate(zip(actual[mode], cases, strict=True)) if v != c[-1]]
                              for mode,cases in groups.items()}
                if stage == "fault":
                    for mode,cases in groups.items():
                        expected = [wrap((-3 - args[0] if mode == "substitute_new" else args[0] - 3))
                                    if name == "fee" else wanted for _,name,args,wanted in cases]
                        if actual[mode] != expected:
                            raise ValueError("injected regression differs from observed dependency fault")
                elif stage == "recovery" and arm == "cpp" and row["repetition"] == 4:
                    if mismatches["ordinary"] or mismatches["substitute_old"] or not mismatches["substitute_new"]:
                        raise ValueError("known nested call was not distinguished from ordinary behavior")
                elif any(mismatches.values()):
                    raise ValueError("a previously accepted submission failed the dependency examples")
                yield {"arm": arm, "repetition":row["repetition"], "stage":stage, "source_sha256":key,
                       "with_examples_sha256":digest(after), "added_bytes":sum(map(len,after.values()))-sum(map(len,before.values())),
                       "actual":actual, "mismatch_indices":mismatches}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    sub = parser.add_subparsers(dest="action")
    prepare = sub.add_parser("prepare", help="restore one registered project and install its public checks")
    prepare.add_argument("project", type=Path, help="new project directory")
    prepare.add_argument("--arm", required=True, choices=ARTIFACTS)
    prepare.add_argument("--repetition", required=True, type=int, choices=range(1, 6))
    prepare.add_argument("--stage", choices=STAGES, default="fault")
    args = parser.parse_args()
    binary = args.binary.resolve()
    if args.action == "prepare":
        row, = (r for r in registered_handoffs() if r["arm"] == args.arm and r["repetition"] == args.repetition)
        args.project.mkdir()
        key = row[STAGES[args.stage]]
        restore(SOURCE_DIR, key, args.project)
        install(args.arm, args.project, binary, examples(200))
        print(json.dumps({"source_sha256":key, "with_examples_sha256":digest(sources(args.project, args.arm))}))
    else:
        for record in replay(binary):
            print(json.dumps(record), flush=True)
