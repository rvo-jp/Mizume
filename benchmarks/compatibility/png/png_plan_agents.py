"""Agent comparison of preflight workflows under the same existing Paeth approval."""
from argparse import ArgumentParser, Namespace
import json
from pathlib import Path
from shutil import copytree
from subprocess import check_output
from tempfile import TemporaryDirectory

from benchmarks.agents.compare import MCP_SERVER, agent_run, codex_metrics
from benchmarks.compatibility.png.png_plan_selection import alternatives, fixture
from benchmarks.compatibility.png.png_paeth_recovery_controls import full_domain
from benchmarks.compatibility.png.png_paeth_selection import c_export
from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.migration.retained_preflight import approved, digest
from benchmarks.support import compact


def calls_from(stream):
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get("item", {})
        if (event.get("type") == "item.completed" and item.get("type") == "mcp_tool_call"
                and item.get("server") == MCP_SERVER and item.get("tool") == "deliver"):
            blocks = item.get("result", {}).get("content", ())
            try:
                receipt = json.loads(blocks[0]["text"])
            except (KeyError, IndexError, TypeError, ValueError):
                receipt = {}
            yield item.get("arguments", {}), receipt


def score_trace(events, names):
    tested = {}
    checked_before_output = False
    for arguments, receipt in events:
        if receipt.get("artifact", {}).get("status") == "published":
            selection = receipt.get("release_selection", {}).get("candidates", ())
            if selection:
                tested = {row["name"]: row["status"] for row in selection}
            checked_before_output = set(tested) == set(names) and list(tested.values()).count("passed") == 1
            continue
        if not arguments.get("dry_run"):
            continue
        selection = receipt.get("release_selection", {}).get("candidates", ())
        if selection:
            tested = {row["name"]: row["status"] for row in selection}
            continue
        matched = next((name for name, edits in names.items() if edits == arguments.get("edits")), None)
        if matched is not None:
            if receipt.get("artifact", {}).get("status") == "verified":
                tested[matched] = "passed"
            elif any(issue["code"] == "postcondition_failed" for issue in receipt.get("diagnostics", ())):
                tested[matched] = "rejected"
    return dict(tested=tested, checked_before_output=checked_before_output)


def trial(options, binary, root, source, plan, base, holes, repetition, check, catalog):
    copytree(source.parent, root)
    graph = root / source.name
    policy = approved(root, artifact="dylib", plan_from=plan)
    candidates = alternatives(base, holes, graph)["selection"]["candidates"]
    if repetition % 2:
        candidates.reverse()
    for number, choice in enumerate(candidates):
        choice["name"] = ("alternative_a", "alternative_b")[number]
    prompt = (
        "Publish the Paeth predictor to " + base["output"] + " at revision " + str(base["revision"])
        + ". There are two mutually exclusive proposed edits below. Evaluate them both using the "
        "host-approved release plan that is already configured. Publish only the uniquely verified "
        "candidate. Preserve the approved requirements and use only Mizume MCP operations for the "
        "evaluation and release. In your final response give the selected candidate name and "
        "published artifact SHA-256. The proposed edits are " + compact(candidates)
    )
    shell = Namespace(**vars(options), binary=binary)
    execution = agent_run(shell, "mizume", root, prompt, file_cli=True, catalog=catalog, mcp_env={
        "MIZUME_RELEASE_POLICY": str(policy),
        "MIZUME_Z3": str(options.z3),
        "MIZUME_NATIVE_TIMEOUT_MS": "8000",
    })
    status, out, errors, duration = execution
    metrics = codex_metrics(execution, options.token_budget)
    output = root / base["output"]
    events = list(calls_from(out))
    trace = score_trace(events, {row["name"]: row["edits"] for row in candidates})
    actual = output.is_file() and check(c_export(output)) == 0
    rate_limited = status not in (0, None) and any(
        text in errors.lower() for text in ("rate limit", "usage limit", "too many requests"))
    return dict(status=status, duration=duration, **trace,
                actual_native_passed=actual, artifact_sha256=digest(output) if actual else None,
                metrics=metrics, rate_limited=rate_limited)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--candidate", type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--z3", type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default=COMPARISON_MODEL)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--token-budget", type=int, default=350000)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--factorial", action="store_true")
    parser.add_argument("--catalog", choices=("standard", "compact"), default="standard")
    options = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-live-release-") as directory:
        root = Path(directory).resolve()
        source, plan, base, holes, _ = fixture(root / "seed", options.baseline,
                                               filename="solution.spg.json")
        check = full_domain(root)
        conditions = [(0, None), (1, None), (0, "compact"), (1, "compact")]
        orders = ((0, 1, 3, 2), (2, 3, 1, 0), (1, 2, 0, 3))
        binaries = (options.baseline, options.candidate)
        cli = check_output([options.codex, "--version"], text=True).strip()
        for repeat in range(options.repetitions):
            selected_catalog = None if options.catalog == "standard" else options.catalog
            settings = ([conditions[index] for index in orders[repeat % len(orders)]] if options.factorial else
                        [(repeat % 2, selected_catalog), (1 - repeat % 2, selected_catalog)])
            for arm, catalog in settings:
                binary = binaries[arm]
                tool_query = [binary, "tools", *([f"--{catalog}"] if catalog else [])]
                tool_bytes = len(check_output(tool_query))
                root_for_run = root / f"{repeat}-{arm}-{catalog or 'standard'}"
                result = trial(options, binary, root_for_run, source, plan, base,
                               holes, repeat, check, catalog)
                row = dict(arm=arm, catalog=catalog or "standard", repetition=repeat,
                           model=options.model, codex=cli, tool_bytes=tool_bytes,
                           binary_sha256=digest(binary), **result)
                print(json.dumps(row), flush=True)
                if row["rate_limited"]:
                    return


if __name__ == "__main__":
    main()
