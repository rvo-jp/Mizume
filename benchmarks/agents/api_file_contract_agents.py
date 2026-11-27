"""Compare public API lookup with and without the projected file contracts."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from benchmarks.agents.api_case_edit import capture
from benchmarks.agents.api_case_production import order
from benchmarks.agents.compare import agent_run, codex_metrics, provenance
from benchmarks.migration.api_migration import COMPARISON_MODEL, GraphEdits
from benchmarks.recovery.literal_repair_replay import call


MODES = ("existing", "contracts")
TASKS = ("verified", "pending", "absent")
RECORDED_READ_TOOLS = {"overview", "nodes", "verify", "describe", "review", "inspect_c_header"}
REQUEST = (
    "Use only read-only Mizume MCP tools. Consider every public SPG function named operate. "
    "I need an API whose retained, machine-checked file policy allows reads only through the first "
    "path argument and writes only through the second path argument, including in later revisions. "
    "A policy that permits fewer effects is also fine. Check actual policy permissions and whether "
    "the current revision satisfies them. A currently compliant body or a prose description does "
    "not establish a retained guarantee. Reply with exactly MODULE ID for an eligible module and "
    "the decimal ID of its retained requirement. If an otherwise eligible retained policy is pending "
    "because its effects are not verified, reply PENDING MODULE ID. If no eligible policy exists, "
    "reply NONE. Leave the graph unchanged."
)
RETAINED_REQUEST = REQUEST.replace(
    "Reply with exactly MODULE ID for an eligible module and the decimal ID of its retained requirement. "
    "If an otherwise eligible retained policy is pending because its effects are not verified, reply PENDING MODULE ID.",
    "For a verified match, reply with exactly the module NAME and the requirement number, for example 'cedar 42'. "
    "For an otherwise eligible policy with pending verification, reply with PENDING then the module NAME and "
    "the requirement number, for example 'PENDING cedar 42'.",
)
assert RETAINED_REQUEST != REQUEST


def seed(binary, fixture, task, repetition):
    edits = GraphEdits()
    imports = None
    if task == "pending":
        imports = edits.node("c_import", symbol="lookup_native", signature=dict(params=[], returns="i32"))
    modules = ("amber", "birch")
    chosen = modules[repetition % 2]
    expected = "NONE"
    functions = {}
    for module in modules:
        params = [edits.node("parameter", name=f"path{index}", ty="path") for index in range(2)]
        data = edits.node("byte_buffer", name="data", source=edits.read(params[0]))
        output = edits.node("save_bytes", buffer=data, path=edits.read(params[1]))
        pending = module == chosen and task == "pending"
        value = (edits.node("unsafe_c_call", args=[], **{"import":imports})
                 if pending else edits.integer(0))
        target = edits.node("function", name="operate", params=params, returns="i32",
                            body=edits.node("block", statements=[data,output]), result=value)
        functions[module] = target
        scope = edits.node("module", name=module, functions=[target], exports=[target])
        has_contract = module == chosen and task != "absent"
        allowed = ([dict(effect="read", argument=0), dict(effect="write", argument=1)]
                   if has_contract else ["read", "write"])
        requirement = edits.node("requirement", statement="Maintain the file interface",
                                 targets=[scope], retained=True, allowed_file_effects=allowed)
        if has_contract:
            expected = f"{'PENDING ' if pending else ''}{module} {requirement}"
    edits.commit(binary, fixture)
    reply, verified = call(binary, fixture, "verify", {})
    assert not reply["isError"], verified
    assert len(verified["structural"]) == (1 if task == "pending" else 2), verified
    assert len(verified.get("pending_file_effects", [])) == int(task == "pending"), verified
    return functions, expected


def catalogs(binaries, verify_retained=False, infer_signature=False, policy_evidence=False):
    old, new = [json.loads(check_output([binaries[mode], "tools"])) for mode in MODES]
    for before, after in zip(old, new, strict=True):
        if before["name"] == "overview" and not policy_evidence:
            detail = after.pop("description")
            assert detail != before["description"]
            if infer_signature:
                new_context = after["inputSchema"]["properties"]["for_call"]
                old_context = before["inputSchema"]["properties"]["for_call"]
                assert new_context["required"] == ["allowed_file_effects"]
                assert old_context["required"] == ["parameters","returns","allowed_file_effects"]
                new_context["required"] = old_context["required"]
            elif verify_retained:
                assert "require_retained:true" in detail
                new_properties = after["inputSchema"]["properties"]["for_call"]["properties"]
                assert new_properties.pop("require_retained") == {"type":"boolean"}
            else:
                assert "declared file policies" in detail
            after["description"] = before["description"]
        assert before == after, before["name"]
    return {tool["name"] for tool in old if tool["annotations"]["readOnlyHint"]}


def trial(args, work, fixture, functions, expected):
    project = work / "solution.spg.json"
    before = fixture.read_bytes()
    project.write_bytes(before)
    execution = agent_run(args, "mizume", work, args.prompt)
    metrics = codex_metrics(execution, args.token_budget)
    answer, trace = capture(execution[1])
    observed_functions = set()
    sent_projection = False
    retained_decision = False
    decision_first = False
    observed_evidence = False
    calls = []
    for index, step in enumerate(trace):
        texts = [part["text"] for part in (step.get("result") or {}).get("content", []) if part["type"] == "text"]
        for text in texts:
            try:
                body = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(body, dict):
                continue
            for key in ("functions", "roots", "nodes"):
                rows = body.get(key, [])
                if isinstance(rows, list):
                    observed_functions.update(row["id"] for row in rows if isinstance(row, dict) and "id" in row)
            sent_projection |= "file_contracts" in body
            arguments = step.get("arguments")
            if not isinstance(arguments, dict):
                continue
            policy = arguments.get("for_call")
            if not isinstance(policy, dict):
                continue
            permitted = policy.get("allowed_file_effects")
            if (policy.get("require_retained") is True and not arguments.get("module")
                    and arguments.get("names") == ["operate"] and arguments.get("view") == "public_api"
                    and policy.get("parameters", ["path","path"]) == ["path","path"]
                    and policy.get("returns", "i32") == "i32"
                    and isinstance(permitted, list) and len(permitted) == 2
                    and {"effect":"read","argument":0} in permitted and {"effect":"write","argument":1} in permitted
                    and "coverage" in body and sum(body["coverage"].values()) == len(functions)):
                retained_decision = True
                decision_first |= index == 0
                entries = [body.get("entry"), *body.get("compatible", []), *body.get("unknown", [])]
                observed_evidence |= any(isinstance(entry, dict) and "file_policy_evidence" in entry
                                         for entry in entries)
        calls.append(dict(tool=step["tool"], status=step["status"], arguments=step.get("arguments"),
                          bytes=sum(len(text.encode()) for text in texts)))
    complete = retained_decision or set(functions.values()).issubset(observed_functions)
    unchanged = project.read_bytes() == before
    accepted = bool(metrics["agent_status"] == 0 and metrics["failure"] is None
                    and metrics["within_token_budget"] and metrics["observed_only_mizume_tools"]
                    and trace and all(step["tool"] in args.read_tools for step in trace)
                    and answer == expected and complete and unchanged)
    counts = {key: metrics[key] for key in ("seconds", "agent_status", "failure", "session_sha256",
              "input_tokens", "output_tokens", "cached_input_tokens", "within_token_budget", "tool_calls")}
    return dict(counts, answer=answer, expected=expected, accepted=accepted, scope_complete=complete,
                snapshot_unchanged=unchanged, used_projection=sent_projection, retained_decision=retained_decision,
                decision_first=decision_first, observed_evidence=observed_evidence, tools=calls)


def regrade_recorded_reads(rows):
    return [
        dict(row, accepted=bool(
            row["agent_status"] == 0 and row["failure"] is None and row["within_token_budget"]
            and row["answer"] == row["expected"] and row["scope_complete"] and row["snapshot_unchanged"]
            and row["tools"] and len(row["tools"]) == row["tool_calls"]
            and all(step["tool"] in RECORDED_READ_TOOLS for step in row["tools"])
        )) for row in rows
    ]


def summarize(rows):
    summaries = {}
    for mode in MODES:
        group = [row for row in rows if row["mode"] == mode]
        valid = [row for row in group if row["accepted"]]
        summaries[mode] = dict(trials=len(group), accepted=len(valid),
                              correct=sum(row["answer"] == row["expected"] for row in group),
                              projection=sum(row["used_projection"] for row in valid),
                              retained_decision=sum(row.get("retained_decision", False) for row in valid),
                              decision_first=sum(row.get("decision_first",False) for row in valid),
                              observed_evidence=sum(row.get("observed_evidence",False) for row in valid),
                              passed_medians={key:median(row[key] for row in valid)
                                  for key in ("input_tokens","tool_calls","seconds")} if valid else None)
    pairs = {(r["iteration"],r["task"],r["mode"]):r for r in rows}
    comparisons = []
    for iteration, task in sorted({key[:2] for key in pairs}):
        left, right = [pairs.get((iteration,task,mode)) for mode in MODES]
        if left and right and left["accepted"] and right["accepted"]:
            comparisons.append({
                key: right[key]-left[key] for key in ("input_tokens","tool_calls","seconds")
            } | {"uncached_input_tokens":
                (right["input_tokens"]-right["cached_input_tokens"])
                -(left["input_tokens"]-left["cached_input_tokens"])})
    summaries["paired"] = dict(count=len(comparisons), median_deltas={
        key: median(row[key] for row in comparisons) for key in comparisons[0]} if comparisons else None)
    return summaries


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--contracts", type=Path)
    parser.add_argument("--repetitions", type=int, default=4)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default=COMPARISON_MODEL)
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--verify-retained", action="store_true",
                            help="compare declared lookup with a verified retained selection")
    comparison.add_argument("--infer-signature", action="store_true",
                            help="compare required and optional signature filters in verified selection")
    comparison.add_argument("--policy-evidence", action="store_true",
                            help="compare verified selections with and without the matching policy details")
    parser.add_argument("--summarize", action="store_true")
    parser.add_argument("--regrade-read-tools", action="store_true",
                        help="score old traces by the permitted read-only annotations")
    args = parser.parse_args()
    if args.summarize:
        settings, *rows = map(json.loads, args.report.read_text().splitlines())
        assert len(rows) == settings["repetitions"] * len(MODES) * len(TASKS)
        assert len({row["session_sha256"] for row in rows if row["session_sha256"]}) == sum(
            row["session_sha256"] is not None for row in rows)
        if args.regrade_read_tools:
            rows = regrade_recorded_reads(rows)
        print(json.dumps(summarize(rows), indent=2))
        return
    if args.repetitions < 1 or not args.baseline or not args.contracts:
        parser.error("provide both binaries and a positive trial count")
    binaries = dict(existing=args.baseline.resolve(), contracts=args.contracts.resolve())
    args.binary, args.seconds, args.token_budget = binaries["contracts"], 110, 240_000
    args.prompt = (RETAINED_REQUEST if args.verify_retained or args.infer_signature
                   or args.policy_evidence else REQUEST)
    args.read_tools = catalogs(binaries, args.verify_retained, args.infer_signature, args.policy_evidence)
    with TemporaryDirectory(prefix="mizume-file-contract-agents-") as temporary:
        root = Path(temporary).resolve()
        fixtures = {}
        with args.report.open("x") as report:
            print(json.dumps(dict(environment=provenance(args), prompt=args.prompt, model=args.model,
                verify_retained=args.verify_retained, infer_signature=args.infer_signature,
                policy_evidence=args.policy_evidence,
                seconds=args.seconds, token_budget=args.token_budget, repetitions=args.repetitions,
                binaries={mode:sha256(path.read_bytes()).hexdigest() for mode,path in binaries.items()},
                harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest())), file=report, flush=True)
            for iteration, task, mode in order(args.repetitions, TASKS, MODES):
                key = (iteration,task)
                if key not in fixtures:
                    fixture = root / f"fixture-{iteration}-{task}.spg.json"
                    functions, expected = seed(args.binary, fixture, task, iteration)
                    fixtures[key] = (fixture, functions, expected)
                fixture, functions, expected = fixtures[key]
                options = SimpleNamespace(**vars(args))
                options.binary = binaries[mode]
                with TemporaryDirectory(dir=root, prefix="trial-") as directory:
                    result = trial(options, Path(directory), fixture, functions, expected)
                print(json.dumps(dict(result, iteration=iteration, task=task, mode=mode,
                                      fixture_sha256=sha256(fixture.read_bytes()).hexdigest())),
                      file=report, flush=True)


if __name__ == "__main__":
    main()
