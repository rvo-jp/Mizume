"""Run matched Codex maintenance handoffs for one API migration scale and retain stage evidence."""

import argparse
import hashlib
import json
from pathlib import Path
import random
import shutil
import tempfile
import time

from benchmarks.migration.api_migration import COMPARISON_MODEL, grade, write_project
from benchmarks.agents.compare import ARTIFACTS, edit_size, launch, provenance, version
from benchmarks.support import BuildError, ROOT
from benchmarks.migration.migration_replay import archive, digest, restore, source_directory, sources
from benchmarks.migration.public_migration import InjectionUnavailable, compilation_database, grade_public, inject_in_copy, make_public, verify_fault
from benchmarks.recovery.recovery_examples import HINT, check_supplied, fixture_contents, install, observe, starting_examples, starting_values


def internal_prompt(callers, phase):
    task = ("Change the existing internal fee(n) API to fee(n, delta), returning n + delta. "
            "All existing routes must keep passing their original adjusted n, and explicitly pass 3 as delta."
            if phase == "uniform" else
            f"Change only the fee policy for route_{callers-1:04d}. It must pass -2 for delta. "
            "Every other route must still pass 3. Keep the two-argument fee API.")
    return (f"{task} Keep wrapping signed 32-bit semantics, all route and reserve interfaces, and their "
              "existing behavior except the requested change. Each route must continue using fee. "
              "Keep the existing component and file boundaries. Do not add an executable entry.")


def public_prompt(arm, phase):
    task = ("Add the public rates::fee_with_delta(n, delta) returning n + delta. Keep the existing public "
            "rates::fee(n) binding and signature and have it delegate to the new function with delta 3. "
            "Migrate each route to call the new function directly with the original adjusted n and delta 3."
            if phase == "migration" else
            "The previously accepted library has a regression. An existing external client calling rates::fee(0) "
            "expects 3 and the check fails. Restore its compatibility and keep the migrated API and all routes correct.")
    layout = {"mizume":"Keep the rates and routes module boundaries.",
              "rust":"Keep the legacy API implementation in legacy.rs and the adjustable API in adjustable.rs.",
              "cpp":"Keep the legacy API implementation in legacy.cpp and the adjustable API in adjustable.cpp."}
    return (f"{task} Keep wrapping signed 32-bit semantics, the public route and reserve interfaces, and all "
            f"existing client behavior. Keep the library free of an executable entry. {layout[arm]}")


def migration_delivery(args, arm, tool, public):
    return "Use only the configured Mizume MCP tools and commit the graph." if arm == "mizume" else (
        f"Use any local editor, compiler, batch script or refactoring tool. A language server is available "
        f"at {args.rust_analyzer if arm == 'rust' else args.clangd}. The optional Python tool {tool} "
        "supports references, rename and codeAction. Use --help for its arguments. Preserve the public "
        f"route and reserve functions and the {'public' if public else 'internal'} rates component.")


def trial(args, arm, repetition, tool, sessions, *, cases=()):
    accepted = None
    public = args.scenario == "public"
    grader = grade_public if public else grade
    phases = ("migration", "recovery") if public else ("uniform", "exception")
    for phase in phases:
        with tempfile.TemporaryDirectory(prefix="migration-trial-") as temp:
            root = Path(temp).resolve()
            workspace = root / "project"
            workspace.mkdir()
            start = time.monotonic()
            bindings = None
            if public:
                bindings = make_public(arm, workspace, args.binary, args.callers, args.unrelated, False)
            else:
                write_project(arm, workspace, args.binary, args.callers, args.unrelated)
            if accepted is not None:
                for name in sources(workspace, arm):
                    (workspace / name).unlink()
                for name, data in accepted.items():
                    path = workspace / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            before = sources(workspace, arm)
            preparation = {}
            if cases and accepted is None:
                original_size = sum(map(len, before.values()))
                identities = install(arm, workspace, args.binary, cases)
                before = sources(workspace, arm)
                original = fixture_contents(arm, before, identities)
                preparation["example_bytes_added"] = sum(map(len, before.values())) - original_size
            if accepted is not None and digest(before) != digest(accepted):
                raise ValueError("handoff differs from accepted source")
            handoff = {}
            if phase == "recovery":
                handoff["handoff_sha256"] = digest(before)
                if arm == "cpp":
                    compilation_database(workspace)
                try:
                    inject_in_copy(arm, workspace, args.binary)
                    handoff["fault_checks"] = verify_fault(arm, workspace, args.binary, args.callers, args.unrelated, bindings)
                except ValueError as error:
                    if cases and isinstance(error, BuildError):
                        handoff["fault_diagnostics"] = error.codes
                    yield {**handoff, "arm":arm, "phase":phase, "repetition":repetition, "passed":False,
                           "input_sha256":archive(args.sources, sources(workspace, arm)),
                           "failure":"injection_unavailable" if isinstance(error, InjectionUnavailable) else "fault_check_failed",
                           "session_sha256":None, "agent_status":None, "input_tokens":0, "output_tokens":0,
                           "tool_calls":0, "seconds":0, "setup_seconds":time.monotonic()-start, "within_token_budget":True}
                    return
                before = sources(workspace, arm)
            initial_hash = archive(args.sources, before)
            if cases:
                if arm == "mizume":
                    preparation["starting_revision"] = json.loads(before[ARTIFACTS[arm]])["revision"]
                with tempfile.TemporaryDirectory() as check_dir:
                    check_start = Path(check_dir)
                    restore(args.sources, initial_hash, check_start)
                    preparation["starting_examples"] = observe(arm, check_start, args.binary, cases, identities)
                    if preparation["starting_examples"] != starting_values(cases, phase):
                        raise ValueError("public examples disagree with the required starting state")
            setup_seconds = time.monotonic() - start
            prompt = public_prompt(arm, phase) if public else internal_prompt(args.callers, phase)
            delivery = migration_delivery(args, arm, tool, public)
            if cases:
                delivery += f" Preserve the {len(cases)} supplied public examples and their expected values. " + HINT[arm]
            print(f"trial {repetition} {arm} {phase}", flush=True)
            row = launch(args, arm, workspace, prompt, delivery=delivery, observe_commands=True)
            # Raw error text may include workspace paths. Keep structured diagnostic codes.
            for step in row["mizume_trace"]:
                step.pop("tool_error", None)
            row.update(handoff)
            row.update(preparation)
            row.update(arm=arm, repetition=repetition, phase=phase, input_sha256=initial_hash,
                       setup_seconds=setup_seconds, peak_context_tokens=None)
            session = row.get("session_sha256")
            if session and session in sessions:
                raise ValueError("agent session was reused")
            if session:
                sessions.add(session)
            if row["failure"] is None or cases:
                start = time.monotonic()
                try:
                    after = sources(workspace, arm)
                    row["output_sha256"] = archive(args.sources, after)
                    submitted = workspace
                    if cases:
                        submitted = root / "submitted"
                        restore(args.sources, row["output_sha256"], submitted)
                    row["edit_size"] = {name: edit_size(arm, before.get(name, b""), after.get(name, b""))
                                        for name in sorted(before.keys() | after.keys())
                                        if before.get(name) != after.get(name)}
                    row["checks"] = grader(arm, submitted, args.binary, args.callers, args.unrelated, phase)
                    if cases:
                        row.update(check_supplied(arm, submitted, args.binary, cases, identities, original))
                except (OSError, ValueError, KeyError) as error:
                    row["grading_failure"] = type(error).__name__
                row["grading_seconds"] = time.monotonic() - start
            row["passed"] = bool(session and row["failure"] is None and not row.get("grading_failure")
                                 and (not cases or (row.get("examples_preserved") is True
                                      and row.get("example_results") == [case[-1] for case in cases]))
                                 and row.get("checks") and all(all(v) for v in row["checks"].values())
                                 and row["within_token_budget"] and (arm != "mizume" or
                                 (row["observed_only_mizume_tools"] and
                                  any("committed_revision" in call for call in row["mizume_trace"]))))
            yield row
            if not row["passed"]:
                return
            accepted = after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new JSONL file")
    parser.add_argument("--scenario", choices=("internal", "public"), default="internal")
    parser.add_argument("--callers", type=int, choices=(2, 32, 200), required=True)
    parser.add_argument("--unrelated", type=int, choices=(0, 200), required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--handshake-baseline", type=Path, help="run the registered four-condition public maintenance comparison")
    parser.add_argument("--rust-analyzer", required=True)
    parser.add_argument("--clangd", default="clangd")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default=COMPARISON_MODEL, help="alternate models are allowed in pilot mode")
    parser.add_argument("--pilot", action="store_true", help="one repetition for calibration, outside the adoption comparison")
    args = parser.parse_args()
    if not args.pilot and args.model != COMPARISON_MODEL:
        parser.error(f"the registered comparison requires {COMPARISON_MODEL}")
    args.seconds, args.token_budget = 180, 350_000
    args.binary = args.binary.resolve()
    cases, binaries = (), {}
    if args.handshake_baseline:
        from benchmarks.agents.handshake_calibration import BINARIES
        if (args.pilot or (args.scenario, args.callers, args.unrelated) != ("public", 200, 200)):
            parser.error("the initialization comparison requires public, 200 callers and 200 unrelated functions")
        binaries = {"before": args.handshake_baseline.resolve(), "after": args.binary}
        if any(hashlib.sha256(path.read_bytes()).hexdigest() != BINARIES[name] for name, path in binaries.items()):
            parser.error("unexpected initialization comparison binary")
        cases = starting_examples(args.callers, args.unrelated)
    rng = random.Random(0)
    sessions = set()
    tools = {key: version([path, "--version"]) for key, path in (("rust_analyzer", args.rust_analyzer), ("clangd", args.clangd))}
    if not all(tools.values()):
        parser.error("both language servers must be executable")
    repetitions = 1 if args.pilot else 5
    with args.output.open("x") as report, tempfile.TemporaryDirectory(prefix="migration-tools-") as temp:
        args.sources = source_directory(args.output)
        args.sources.mkdir(exist_ok=True)
        tool = Path(temp) / "lsp_query.py"
        shutil.copyfile(ROOT / "benchmarks/agents/lsp_query.py", tool)
        config = {"scenario":args.scenario, "mode": "pilot" if args.pilot else "comparison", "callers": args.callers, "unrelated": args.unrelated,
                  "repetitions": repetitions, "model": args.model, "seconds_limit": args.seconds,
                  "token_limit": args.token_budget, "seed": 0, "environment": {**provenance(args), **tools}}
        if binaries:
            config["handshake_binaries"] = BINARIES
        print(json.dumps({"config": config}), file=report, flush=True)
        for repeat in range(1, repetitions + 1):
            order = ["before", "after", "rust", "cpp"] if binaries else list(ARTIFACTS)
            rng.shuffle(order)
            for condition in order:
                arm = "mizume" if condition in binaries else condition
                if binaries:
                    args.binary = binaries.get(condition, binaries["after"])
                for row in trial(args, arm, repeat, tool, sessions, cases=cases):
                    if binaries:
                        row.update(condition=condition, binary_sha256=BINARIES["before" if condition == "before" else "after"])
                    print(json.dumps(row), file=report, flush=True)


if __name__ == "__main__":
    main()
