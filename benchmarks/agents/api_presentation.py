"""Compare API lookup detail and rendering in fresh Codex sessions."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
from statistics import median
import sys
import tempfile
from types import SimpleNamespace

from benchmarks.support import GraphEdits, ROOT, run
from benchmarks.agents.compare import agent_run, codex_metrics, provenance
from benchmarks.migration.api_migration import COMPARISON_MODEL


DETAILS = ("signature", "contract", "implementation")
FORMATS = ("json", "lines")
CASES = (-(2**31), -17, 0, 19, 2**31 - 1)
STATEMENTS = {
    "signed": "Returns the input unchanged, including negative values.",
    "clamped": "Returns zero for a negative input and otherwise returns the input unchanged.",
}
REQUESTS = {
    "signed": "I need to preserve signed adjustments for an audit. Select the API that preserves negative inputs.",
    "clamped": "I need a nonnegative count for a display. Select the API that replaces negative inputs with zero.",
}
RULES = (
    "Call lookup_api with no arguments first. If you need more detail, call lookup_api again "
    "with the desired detail level. Use only lookup_api. Finish with the selected function ID "
    "as a decimal integer by itself, or UNKNOWN if you cannot tell."
)
TOOL = {
    "name": "lookup_api",
    "description": (
        "Find the public normalize functions in the project. The default view "
        "may omit details. Request a contract or implementation when needed."
    ),
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "inputSchema": {
        "type": "object",
        "properties": {"detail": {"enum": ["contract", "implementation"]}},
        "additionalProperties": False,
    },
}


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def call(binary, path, tool, args):
    status, output, _, _ = run([binary, "call", path, tool, json_text(args)], path.parent, 20)
    if status != 0:
        raise ValueError(f"Mizume {tool} failed: {output}")
    return json.loads(output)


def seed(binary, path, policies):
    graph = GraphEdits()
    expected = {}
    for module, policy in zip(("atlas", "birch"), policies, strict=True):
        argument, = graph.parameters(("n",))
        value = graph.node("let", name="value", ty="i32", value=graph.read(argument))
        limit = graph.binary("less_than", graph.read(argument), graph.integer(0))
        replacement = graph.integer(0) if policy == "clamped" else graph.read(argument)
        update = graph.node("set", binding=value, value=replacement)
        then = graph.node("block", statements=[update])
        branch = graph.node("if", condition=limit, then_block=then,
                            else_block=graph.node("block", statements=[]))
        body = graph.node("block", statements=[value, branch])
        function = graph.node("function", name="normalize", params=[argument], body=body,
                              result=graph.read(value), returns="i32")
        graph.node("module", name=module, functions=[function], exports=[function])
        for integer in CASES:
            graph.node("requirement", statement=STATEMENTS[policy], targets=[function], retained=True,
                       inputs=[integer], expected_result=max(0, integer) if policy == "clamped" else integer)
        expected[policy] = function
    graph.commit(binary, path)
    verified = call(binary, path, "verify", {"summary": True, "strict": True})
    if verified["native_checks"] != len(CASES) * len(policies):
        raise ValueError(f"expected every fixture condition to run: {verified}")
    return expected


def projection(binary, path, detail):
    found = call(binary, path, "overview", {"names": ["normalize"]})
    ids = {root["id"] for root in found["roots"]}
    overview = call(binary, path, "overview", {})
    modules = {root["id"]: root["name"] for root in overview["roots"] if root["kind"] == "module"}
    functions = [
        {key: root[key] for key in ("id", "name", "parameters", "returns", "exported")}
        | {"module": modules[root["module"]]}
        for root in found["roots"]
    ]
    if detail != "signature":
        requirements = [root["id"] for root in overview["roots"] if root["kind"] == "requirement"]
        saved = call(binary, path, "nodes", {"ids": requirements})
        for function in functions:
            linked = [row for row in saved["nodes"] if row["node"]["targets"] == [function["id"]]]
            contracts = {row["node"]["statement"] for row in linked}
            if len(contracts) != 1:
                raise ValueError("fixture must have one distinct contract per function")
            function["contract"] = {
                "statement": next(iter(contracts)),
                "example_ids": [row["id"] for row in linked],
            }
    result = {"revision": found["revision"], "detail": detail, "functions": functions}
    if detail == "implementation":
        body = call(binary, path, "overview", {"names": ["normalize"], "include_nodes": True})
        if not ids.issubset(set(map(int, body["nodes"]))):
            raise ValueError("implementation view lost functions")
        result["nodes"] = body["nodes"]
    return result


def render(view, encoding):
    if encoding == "json":
        return json_text(view)
    lines = [f'revision {view["revision"]}, detail {view["detail"]}']
    for fn in view["functions"]:
        params = ", ".join(f'{arg["name"]}: {arg["type"]}' for arg in fn["parameters"])
        access = "public" if fn["exported"] else "private"
        lines.append(f'{access} fn #{fn["id"]} {fn["module"]}::{fn["name"]}({params}) -> {fn["returns"]}')
        contract = fn.get("contract")
        if contract is not None:
            cases = ", ".join(f"#{node}" for node in contract["example_ids"])
            lines.append(f'  contract {json_text(contract["statement"])} (examples {cases})')
    for identifier, node in view.get("nodes", {}).items():
        lines.append(f'node #{identifier} {json_text(node)}')
    return "\n".join(lines)


def serve(path):
    encoding = os.environ["MIZUME_PRESENTATION_FORMAT"]
    default = os.environ["MIZUME_PRESENTATION_DETAIL"]
    binary = Path(os.environ["MIZUME_PRESENTATION_BINARY"])
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        response = {"jsonrpc": "2.0", "id": request["id"]}
        params = request.get("params", {})
        match request["method"]:
            case "initialize":
                response["result"] = {
                    "protocolVersion": params["protocolVersion"],
                    "serverInfo": {"name": "mizume-api-lookup-study", "version": "1"},
                    "capabilities": {"tools": {}},
                }
            case "ping":
                response["result"] = {}
            case "tools/list":
                response["result"] = {"tools": [TOOL]}
            case "tools/call":
                detail = params.get("arguments", {}).get("detail", default)
                if params["name"] == TOOL["name"] and detail in DETAILS:
                    content = render(projection(binary, path, detail), encoding)
                    response["result"] = {"content": [{"type": "text", "text": content}], "isError": False}
                else:
                    response["error"] = {"code": -32602, "message": "Invalid params"}
            case _:
                response["error"] = {"code": -32601, "message": "Method not found"}
        print(json_text(response), flush=True)


def schedule(count):
    rng = random.Random(6509)
    variants = [(detail, encoding) for detail in DETAILS for encoding in FORMATS]
    for number in range(1, count + 1):
        policies = list(STATEMENTS)
        if (number - 1) % 4 >= 2:
            policies.reverse()
        goal = list(STATEMENTS)[(number - 1) % 2]
        for detail, encoding in rng.sample(variants, len(variants)):
            yield number, policies, goal, detail, encoding


def observations(output):
    answer = None
    calls = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = event.get("item", {})
        if event.get("type") != "item.completed":
            continue
        if item.get("type") == "agent_message":
            answer = item["text"].strip()
        elif item.get("type") == "mcp_tool_call" and item.get("server") == "mizume":
            calls.append(item)
    if answer and re.fullmatch(r"[1-9][0-9]*", answer):
        return int(answer), calls
    return ("UNKNOWN" if answer == "UNKNOWN" else None), calls


def classify(metrics, answer, expected, trace):
    performed = bool(trace and trace[0]["arguments"] == {} and metrics["observed_only_mizume_tools"]
                     and all(step["matched_response"] for step in trace))
    return bool(performed and metrics["agent_status"] == 0 and metrics["failure"] is None
                and metrics["within_token_budget"] and answer == expected)


def trial(args, launcher, work, fixture, expected, goal, detail, encoding):
    path = work / "solution.spg.json"
    path.write_bytes(fixture.read_bytes())
    options = SimpleNamespace(binary=launcher, codex=args.codex, model=args.model, seconds=args.seconds)
    environment = {"MIZUME_PRESENTATION_BINARY": str(args.binary),
                   "MIZUME_PRESENTATION_DETAIL": detail, "MIZUME_PRESENTATION_FORMAT": encoding}
    raw = agent_run(options, "mizume", work, REQUESTS[goal] + " " + RULES, mcp_env=environment)
    metrics = codex_metrics(raw, args.token_budget)
    answer, calls = observations(raw[1])
    trace = []
    for item in calls:
        arguments = item.get("arguments")
        content = (item.get("result") or {}).get("content", [])
        text = "".join(part["text"] for part in content if part["type"] == "text")
        expected_response = None
        if item.get("tool") == TOOL["name"] and isinstance(arguments, dict):
            chosen = arguments.get("detail", detail)
            if set(arguments) <= {"detail"} and chosen in DETAILS:
                expected_response = render(projection(args.binary, path, chosen), encoding)
        trace.append(dict(tool=item.get("tool"), arguments=arguments, bytes=len(text.encode()),
                          matched_response=item.get("status") == "completed" and text == expected_response))
    if path.read_bytes() != fixture.read_bytes():
        raise ValueError("read-only trial changed the fixture")
    accepted = classify(metrics, answer, expected, trace)
    recorded = {key: metrics[key] for key in (
        "agent_status", "failure", "seconds", "session_sha256", "input_tokens", "output_tokens",
        "cached_input_tokens", "within_token_budget", "tool_calls", "observed_only_mizume_tools")
    }
    return dict(recorded, answer=answer, expected=expected, accepted=accepted,
                trace=trace)


def summarize(rows):
    result = {}
    for detail in DETAILS:
        for encoding in FORMATS:
            selected = [r for r in rows if (r["detail"], r["encoding"]) == (detail, encoding)]
            if not selected:
                continue
            valid = [r for r in selected if r["accepted"]]
            result[f"{detail}/{encoding}"] = dict(
                accepted=len(valid),
                trials=len(selected),
                one_call=sum(r["tool_calls"] == 1 for r in valid),
                input_median=median(r["input_tokens"] for r in valid) if valid else None,
                cached_input_median=median(r["cached_input_tokens"] for r in valid) if valid else None,
                output_median=median(r["output_tokens"] for r in valid) if valid else None,
                response_bytes_median=median(sum(step["bytes"] for step in r["trace"]) for r in valid) if valid else None,
                seconds_median=median(r["seconds"] for r in valid) if valid else None,
            )
    return result


def measure(args):
    with tempfile.TemporaryDirectory(prefix="mizume-api-presentation-") as temp:
        work = Path(temp).resolve()
        launcher = work / "mizume-presentation"
        launcher.write_text(
            f"#!{sys.executable}\nimport sys, runpy\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "runpy.run_module('benchmarks.agents.api_presentation', run_name='__main__')\n"
        )
        launcher.chmod(0o755)
        with args.report.open("x") as output:
            print(json_text(dict(kind="settings", repetitions=args.repetitions, model=args.model,
                                 seconds=args.seconds, token_budget=args.token_budget,
                                 requests=REQUESTS, rules=RULES,
                                 harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                                 environment=provenance(args))), file=output, flush=True)
            for number, policies, goal, detail, encoding in schedule(args.repetitions):
                fixture_dir = work / f"fixture-{number}"
                created = not fixture_dir.exists()
                fixture_dir.mkdir(exist_ok=True)
                fixture = fixture_dir / "fixture.spg.json"
                if created:
                    expected = seed(args.binary, fixture, policies)
                tag = f"{number}-{detail}-{encoding}"
                trial_dir = work / tag
                trial_dir.mkdir()
                observation = trial(args, launcher, trial_dir, fixture, expected[goal], goal, detail, encoding)
                print(json_text(dict(observation, kind="trial", repetition=number, detail=detail,
                                     encoding=encoding, goal=goal, policies=policies,
                                     fixture_sha256=sha256(fixture.read_bytes()).hexdigest())),
                      file=output, flush=True)


def smoke(binary):
    with tempfile.TemporaryDirectory() as temp:
        fixture = Path(temp) / "fixture.spg.json"
        expected = seed(binary, fixture, list(STATEMENTS))
        for detail in DETAILS:
            view = projection(binary, fixture, detail)
            assert set(expected.values()) == {fn["id"] for fn in view["functions"]}
            assert all(fn["exported"] for fn in view["functions"])
            assert ("nodes" in view) == (detail == "implementation")
            assert all(("contract" in fn) == (detail != "signature") for fn in view["functions"])
            for encoding in FORMATS:
                print(detail, encoding, len(render(view, encoding).encode()))
            if detail == "contract":
                print(render(view, "lines"))


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "mcp":
        return serve(Path(sys.argv[2]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=8)
    parser.add_argument("--model", default=COMPARISON_MODEL)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--seconds", type=int, default=75)
    parser.add_argument("--token-budget", type=int, default=150_000)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    if args.smoke:
        smoke(args.binary)
    elif args.report is None:
        parser.error("a report path is required")
    elif args.summarize:
        settings, *rows = map(json.loads, args.report.read_text().splitlines())
        if len(rows) != settings["repetitions"] * len(DETAILS) * len(FORMATS):
            raise ValueError("report is incomplete")
        print(json.dumps(summarize(rows), indent=2))
    elif args.repetitions < 1:
        parser.error("repetitions must be positive")
    else:
        measure(args)


if __name__ == "__main__":
    main()
