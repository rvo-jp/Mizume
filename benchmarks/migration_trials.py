"""Run matched Codex maintenance handoffs for one API migration scale and retain stage evidence."""

import argparse
import json
from pathlib import Path
import random
import shutil
import tempfile
import time

from api_migration import COMPARISON_MODEL, grade, write_project
from compare import ARTIFACTS, ROOT, edit_size, launch, provenance, version
from migration_replay import archive, digest, source_directory


def sources(root, arm):
    if arm == "coctra":
        paths = [root / ARTIFACTS[arm]]
    else:
        paths = [p for p in root.rglob("*") if p.is_file()
                 and not {"target", ".git", ".cache"}.intersection(p.relative_to(root).parts)
                 and (p.suffix in {".rs", ".cpp", ".hpp", ".h", ".cc", ".cxx"}
                      or p.name in {"Cargo.toml", "Cargo.lock"})]
    if any(path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) for path in paths):
        raise ValueError("benchmark sources must be regular files inside the trial workspace")
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(paths)}


def trial(args, arm, repetition, tool, sessions):
    accepted = None
    for phase in ("uniform", "exception"):
        with tempfile.TemporaryDirectory(prefix="migration-trial-") as temp:
            root = Path(temp).resolve()
            workspace = root / "project"
            workspace.mkdir()
            start = time.monotonic()
            write_project(arm, workspace, args.binary, args.callers, args.unrelated)
            if accepted is not None:
                for name in sources(workspace, arm):
                    (workspace / name).unlink()
                for name, data in accepted.items():
                    path = workspace / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            before = sources(workspace, arm)
            if accepted is not None and digest(before) != digest(accepted):
                raise ValueError("handoff differs from accepted source")
            setup_seconds = time.monotonic() - start
            initial_hash = archive(args.sources, before)
            task = ("Change the existing internal fee(n) API to fee(n, delta), returning n + delta. "
                    "All existing routes must keep passing their original adjusted n, and explicitly pass 3 as delta."
                    if phase == "uniform" else
                    f"Change only the fee policy for route_{args.callers-1:04d}. It must pass -2 for delta. "
                    "Every other route must still pass 3. Keep the two-argument fee API.")
            prompt = (f"{task} Keep wrapping signed 32-bit semantics, all route and reserve interfaces, and their "
                      "existing behavior except the requested change. Each route must continue using fee. "
                      "Keep the existing component and file boundaries. Do not add an executable entry.")
            delivery = "Use only the configured Coctra MCP tools and commit the graph." if arm == "coctra" else (
                f"Use any local editor, compiler, batch script or refactoring tool. A language server is available "
                f"at {args.rust_analyzer if arm == 'rust' else args.clangd}. The optional Python tool {tool} "
                "supports references, rename and codeAction. Use --help for its arguments. Preserve the public "
                "route and reserve functions and the internal rates component.")
            print(f"trial {repetition} {arm} {phase}", flush=True)
            row = launch(args, arm, workspace, prompt, delivery=delivery, observe_commands=True)
            # Raw error text may include workspace paths. Keep structured diagnostic codes.
            for step in row["coctra_trace"]:
                step.pop("tool_error", None)
            row.update(arm=arm, repetition=repetition, phase=phase, input_sha256=initial_hash,
                       setup_seconds=setup_seconds, peak_context_tokens=None)
            session = row.get("session_sha256")
            if session and session in sessions:
                raise ValueError("agent session was reused")
            if session:
                sessions.add(session)
            if row["failure"] is None:
                start = time.monotonic()
                try:
                    after = sources(workspace, arm)
                    row["output_sha256"] = archive(args.sources, after)
                    row["edit_size"] = {name: edit_size(arm, before.get(name, b""), after.get(name, b""))
                                        for name in sorted(before.keys() | after.keys())
                                        if before.get(name) != after.get(name)}
                    row["checks"] = grade(arm, workspace, args.binary, args.callers, args.unrelated, phase)
                except (OSError, ValueError) as error:
                    row["grading_failure"] = type(error).__name__
                row["grading_seconds"] = time.monotonic() - start
            row["passed"] = bool(session and row.get("checks") and all(all(v) for v in row["checks"].values())
                                 and row["within_token_budget"] and (arm != "coctra" or
                                 (row["observed_only_coctra_tools"] and
                                  any("committed_revision" in call for call in row["coctra_trace"]))))
            yield row
            if not row["passed"]:
                return
            accepted = after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new JSONL file")
    parser.add_argument("--callers", type=int, choices=(2, 32, 200), required=True)
    parser.add_argument("--unrelated", type=int, choices=(0, 200), required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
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
        shutil.copyfile(ROOT / "benchmarks/lsp_query.py", tool)
        config = {"mode": "pilot" if args.pilot else "comparison", "callers": args.callers, "unrelated": args.unrelated,
                  "repetitions": repetitions, "model": args.model, "seconds_limit": args.seconds,
                  "token_limit": args.token_budget, "seed": 0, "environment": {**provenance(args), **tools}}
        print(json.dumps({"config": config}), file=report, flush=True)
        for repeat in range(1, repetitions + 1):
            order = list(ARTIFACTS)
            rng.shuffle(order)
            for arm in order:
                for row in trial(args, arm, repeat, tool, sessions):
                    print(json.dumps(row), file=report, flush=True)


if __name__ == "__main__":
    main()
