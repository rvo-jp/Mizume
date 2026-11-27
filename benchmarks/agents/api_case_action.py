"""Test moving API choice and the ABI copy into one tool invocation."""

import argparse
from base64 import b64decode
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from benchmarks.agents.api_case_edit import ALIAS, MCP_ENV, TASKS, capture, grade, success
from benchmarks.agents.compare import ROOT, agent_run, codex_metrics, provenance
from benchmarks.compatibility.sqlite.sqlite_borrowed_prepare import EXPECTED, build_control, graph_for, prepare
from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.native.native_format import exported_symbols
from benchmarks.recovery.literal_repair_replay import call


TOOL = {
    "name": "apply",
    "description": (
        "Compare the exact scalar examples of every public C export in a module. "
        "If exactly one agrees and every other type-compatible export has saved examples that differ, "
        "copy its C declaration under the new name and validate saved examples before committing. "
        "Returns APPLIED, AMBIGUOUS, CONFLICT, UNRECORDED or NO_MATCH."
    ),
    "annotations": {"readOnlyHint": False, "openWorldHint": False, "destructiveHint": False},
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["module", "symbol", "case"],
        "properties": {
            "module": {"type": "string"},
            "symbol": {"type": "string"},
            "names": {"type": "array", "items": {"type": "string"}},
            "case": {"oneOf": [
                {"type": "object", "required": ["inputs", "expected_result"],
                 "additionalProperties": False, "properties": {
                     "inputs": {"type": "array", "items": {"type": "integer"}},
                     "expected_result": {"type": "integer"},
                 }},
                {"type": "object", "required": ["from_requirement"], "additionalProperties": False,
                 "properties": {"from_requirement": {"type": "integer"}}},
            ]},
        },
    },
}
ABI_FIELDS = ("function", "signature", "arity", "result", "layout")


def alias(binary, graph, module, symbol, case, names=None):
    query = {"view": "public_c_api", "module": module, "case": case}
    if names is not None:
        query["names"] = names
    view = success(*call(binary, graph, "overview", query))
    if view["next_after"] is not None:
        raise ValueError("prototype needs one complete page of public entries")
    entries = view["exports"]
    if names is not None and set(names) != {entry["symbol"] for entry in entries}:
        raise ValueError("an explicitly requested source symbol is missing")
    statuses = {entry["saved_example"]["status"] for entry in entries}
    matching = [entry for entry in entries if entry["saved_example"]["status"] == "matches"]
    count = len(entries)
    if "conflicting" in statuses:
        return {"status": "CONFLICT", "checked_entries": count}
    if "unrecorded" in statuses:
        return {"status": "UNRECORDED", "checked_entries": count}
    if len(matching) > 1:
        return {"status": "AMBIGUOUS", "checked_entries": count}
    if not matching:
        return {"status": "NO_MATCH", "checked_entries": count}
    source, = matching
    node = {"kind": "c_export", "symbol": symbol,
            **{key: source[key] for key in ABI_FIELDS if key in source}}
    arguments = dict(revision=view["revision"], edits=[dict(op="insert", node=node)],
                     verify=True, receipt="summary")
    receipt = success(*call(binary, graph, "apply", arguments))
    return {"status": "APPLIED", "checked_entries": count, "revision": receipt["revision"],
            "id": receipt["inserted"][0]["id"], "source": source["id"],
            "verified_requirements_count": receipt["verified_requirements_count"]}


def serve(project):
    binary = Path(os.environ["MIZUME_CASE_BINARY"])
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        response = {"jsonrpc": "2.0", "id": request["id"]}
        parameters = request.get("params", {})
        match request["method"]:
            case "initialize":
                response["result"] = {
                    "protocolVersion": parameters["protocolVersion"],
                    "serverInfo": {"name": "mizume-alias-study", "version": "1"},
                    "capabilities": {"tools": {}},
                }
            case "ping":
                response["result"] = {}
            case "tools/list":
                response["result"] = {"tools": [TOOL]}
            case "tools/call" if parameters.get("name") == TOOL["name"]:
                try:
                    result = alias(binary, project, **parameters.get("arguments", {}))
                    failed = False
                except (TypeError, ValueError) as error:
                    result, failed = {"message": str(error)}, True
                response["result"] = {
                    "content": [{"type": "text", "text": json.dumps(result, separators=(",", ":"))}],
                    "isError": failed,
                }
            case _:
                response["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(response, separators=(",", ":")), flush=True)


def trial(args, project, fixture, archive, launcher, task):
    project.write_bytes(fixture.read_bytes())
    environment = {MCP_ENV: str(archive.parent), "MIZUME_CASE_BINARY": str(args.binary)}
    parameters = dict(module="SQLite", symbol=ALIAS,
                      case=dict(inputs=[task.input_value], expected_result=task.expected_result))
    if launcher is None:
        with patch.dict(os.environ, environment):
            reply = alias(args.binary, project, **parameters)
        verdict = grade(args.binary, project.parent, project, fixture, archive.parent, task)
        assert reply["status"] == task.reply and verdict["passed"], (reply, verdict)
        return {"reply": reply, "passed": True}
    prompt = (
        "Add the C alias prepare_for_job in the SQLite module by choosing the export whose exact "
        f"saved example for inputs [{task.input_value}] expects {task.expected_result}. "
        "Use only the Mizume MCP tool apply to compare the saved examples and commit the alias. Report only its status."
    )
    options = SimpleNamespace(binary=launcher, codex=args.codex, model=args.model, seconds=90)
    raw = agent_run(options, "mizume", project.parent, prompt, mcp_env=environment)
    metrics = codex_metrics(raw, 220_000)
    reply, actions = capture(raw[1])
    exact_call = (len(actions) == 1 and actions[0]["tool"] == TOOL["name"]
                  and actions[0]["status"] == "completed" and actions[0].get("arguments") == parameters)
    other_actions = []
    for line in raw[1].splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = event.get("item", {})
        if event.get("type") == "item.completed" and item.get("type") in {
            "command_execution", "file_change", "web_search", "mcp_tool_call",
        } and item.get("server") != "mizume":
            other_actions.append(item["type"])
    verdict = grade(args.binary, project.parent, project, fixture, archive.parent, task)
    passed = bool(verdict["passed"] and exact_call and reply == task.reply
                  and metrics["observed_only_mizume_tools"] and metrics["within_token_budget"]
                  and metrics["agent_status"] == 0 and metrics["failure"] is None)
    return {key: metrics[key] for key in ("tool_calls", "input_tokens", "output_tokens",
                                           "cached_input_tokens", "seconds", "failure", "session_sha256")} | {
        "reply": reply, "passed": passed, "grade": verdict, "exact_call": exact_call,
        "other_actions": other_actions,
    }


def check_refusals(binary, root, fixture):
    project = root / "refusals.spg.json"
    original = fixture.read_bytes()
    project.write_bytes(original)
    result = alias(binary, project, "SQLite", ALIAS, {"inputs":[1], "expected_result":999})
    assert result["status"] == "NO_MATCH" and project.read_bytes() == original, result

    view = success(*call(binary, project, "overview", {"view": "public_c_api", "module": "SQLite"}))
    first, = [entry for entry in view["exports"] if entry["symbol"] == "prepare_once"]
    duplicate = dict(kind="requirement", targets=[first["id"]], statement="Conflicting retained example",
                     retained=True, inputs=[1], expected_result=999)
    success(*call(binary, project, "apply", dict(revision=view["revision"], edits=[
        dict(op="insert", node=duplicate),
    ])))
    before = project.read_bytes()
    result = alias(binary, project, "SQLite", ALIAS, {"inputs":[1], "expected_result":142})
    assert result["status"] == "CONFLICT" and project.read_bytes() == before, result


def source_controls(root, archive):
    records = {}
    saved = {name: dict(zip((0, 1), values, strict=True)) for name, values in EXPECTED.items()}
    expected = {name: [*values, values[1]] for name, values in EXPECTED.items()}
    for arm in ("rust", "cpp"):
        records[arm] = {}
        for name, task in TASKS.items():
            if any(task.input_value not in cases for cases in saved.values()):
                status = "UNRECORDED"
            else:
                matches = [symbol for symbol, cases in saved.items()
                           if cases[task.input_value] == task.expected_result]
                status = "APPLIED" if len(matches) == 1 else ("AMBIGUOUS" if matches else "NO_MATCH")
            assert status == task.reply
            result = {"status": status}
            if status == "APPLIED":
                source, = matches
                assert source == task.target
                directory = root / f"source-{arm}-{name}"
                directory.mkdir()
                values = build_control(directory, archive, arm, faulty=False,
                                       aliases=[(ALIAS, source)], inputs=(0, 1, 2))
                assert values == dict(expected, **{ALIAS: expected[source]}), values
                result["native"] = values
            records[arm][name] = result
        wrong = root / f"source-{arm}-wrong"
        wrong.mkdir()
        values = build_control(wrong, archive, arm, faulty=False,
                               aliases=[(ALIAS, "prepare_once")], inputs=(0, 1, 2))
        assert {symbol: values[symbol] for symbol in EXPECTED} == expected
        assert values[ALIAS] != expected["prepare_reused"]
        records[arm]["wrong_alias_detected"] = True
    assert records["rust"] == records["cpp"]
    return records


def xxhash_smoke(binary, root):
    from benchmarks.xxhash.xxhash_call_synthesis import WRAPPERS, api_examples, build_library, check

    first = api_examples(binary, root)
    graph = root / "application" / "solution.spg.json"
    lookup = first["query"]["case"]
    example = str(lookup["from_requirement"])
    image = json.loads(graph.read_bytes())
    fixture, = image["byte_fixtures"]["requirements"][example]
    payload = b64decode(image["byte_fixtures"]["content"][fixture["sha256"]], validate=True)
    expected = image["nodes"][example]["expected_result"] & 0xffffffff
    symbol = "XXH32_replayed"
    arguments = dict(module="hash", symbol=symbol, case=lookup, names=list(WRAPPERS))
    receipt = alias(binary, graph, **arguments)
    if receipt["status"] != "APPLIED":
        raise ValueError(receipt)
    library = build_library("mizume", graph.parent, root / "alias-check", binary)
    cases = [dict(symbol=name, bytes=payload, expected=expected) for name in (symbol, "XXH32_record")]
    verified = check(library, cases)
    if (not all(row["passed"] for row in verified)
            or exported_symbols(library) != {"XXH32", "XXH32_record", "XXH32_unseeded", symbol}):
        raise ValueError(verified)
    return dict(arguments=arguments, receipt=receipt, native=verified, payload_bytes=len(payload))


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "mcp":
        return serve(Path(sys.argv[2]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default=COMPARISON_MODEL)
    parser.add_argument("--repetitions", type=int, default=2)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--xxhash-smoke", action="store_true", help="Check a 1 MiB saved example by ID.")
    parser.add_argument("--source-controls", action="store_true", help="Run the matching source-based controls.")
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    if not args.xxhash_smoke and args.archives is None:
        parser.error("SQLite trials require --archives")
    with tempfile.TemporaryDirectory(prefix="mizume-alias-action-") as temporary:
        root = Path(temporary).resolve()
        if args.xxhash_smoke:
            print(json.dumps(xxhash_smoke(args.binary, root), indent=2, sort_keys=True))
            return
        archive = prepare(root, args.archives.resolve())
        if args.source_controls:
            print(json.dumps(source_controls(root, archive), indent=2, sort_keys=True))
            return
        fixture = root / "fixture.spg.json"
        graph_for(args.binary, fixture, archive)
        launcher = None
        if args.smoke:
            check_refusals(args.binary, root, fixture)
        else:
            launcher = root / "launcher"
            launcher.write_text(
                f"#!{sys.executable}\nimport runpy, sys\nsys.path.insert(0, {str(ROOT)!r})\n"
                "runpy.run_module('benchmarks.agents.api_case_action', run_name='__main__')\n"
            )
            launcher.chmod(0o755)
            print(json.dumps(dict(environment=provenance(args), fixture_sha256=sha256(fixture.read_bytes()).hexdigest(),
                                  model=args.model, repetitions=args.repetitions,
                                  harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest())), flush=True)
        for iteration in range(1, (1 if args.smoke else args.repetitions) + 1):
            for name, task in TASKS.items():
                with tempfile.TemporaryDirectory(dir=root, prefix="trial-") as directory:
                    work = Path(directory)
                    result = trial(args, work / "solution.spg.json", fixture, archive, launcher, task)
                print(json.dumps(dict(result, task=name, repetition=iteration)), flush=True)


if __name__ == "__main__":
    main()
