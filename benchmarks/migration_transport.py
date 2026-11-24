"""Compare identical Kernel requests over MCP stdio and the standard shell."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import shlex
import signal
import statistics
import subprocess
import sys
import tempfile
import time

from api_migration import ARTIFACTS, COMPARISON_MODEL, ROOT
from compare import agent_run, codex_metrics, provenance
from public_migration import INPUTS, check, groups, inspect_solution, make_public

PROJECT = ARTIFACTS["coctra"]
CONDITIONS = [(transport, tool) for transport in ("mcp", "shell") for tool in ("overview", "apply")]
SCALES = [(clients, other) for clients in (2, 32, 200) for other in (0, 200)]


def compact(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def rpc_request(tool, args):
    messages = [
        {"jsonrpc":"2.0", "id":1, "method":"initialize", "params":{"protocolVersion":"2025-06-18", "capabilities":{},
         "clientInfo":{"name":"transport-benchmark","version":"1"}}},
        {"jsonrpc":"2.0", "method":"notifications/initialized"},
        {"jsonrpc":"2.0", "id":2, "method":"tools/call", "params":{"name":tool,"arguments":args}},
    ]
    return "".join(compact(m) + "\n" for m in messages).encode()


def tool_body(result):
    if not isinstance(result, dict) or result.get("isError", False) is not False:
        raise ValueError("MCP tool failed")
    content = result.get("content", [])
    if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
            or content[0].get("type") != "text"):
        raise ValueError("expected one JSON text content")
    return json.loads(content[0]["text"])


def host_call(binary, project, transport, tool, args):
    """wait4 identifies this child, including its peak RSS. Pipes are unnecessary for these bounded replies."""
    if sys.platform not in ("darwin", "linux"):
        raise ValueError("peak RSS units are supported on Darwin and Linux")
    command = [binary, "call", project, tool, compact(args)]
    with tempfile.TemporaryFile() as input_file, tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        if transport == "mcp":
            command = [binary, "mcp", project]
            input_file.write(rpc_request(tool, args))
            input_file.seek(0)
        start = time.monotonic_ns()
        with subprocess.Popen(command, stdin=input_file, stdout=output, stderr=errors) as proc:
            def deadline(signum, frame):
                raise TimeoutError("Kernel operation took over 30 seconds")

            previous = signal.signal(signal.SIGALRM, deadline)
            signal.alarm(30)
            try:
                _, status, usage = os.wait4(proc.pid, 0)
                elapsed = time.monotonic_ns() - start
                proc.returncode = os.waitstatus_to_exitcode(status)
            except TimeoutError:
                proc.kill()
                raise
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, previous)
        if proc.returncode != 0:
            errors.seek(0)
            raise ValueError(f"Kernel exited with {proc.returncode}: {errors.read(400)!r}")
        output.seek(0)
        if transport == "mcp":
            replies = list(map(json.loads, output))
            if [reply["id"] for reply in replies] != [1, 2]:
                raise ValueError("incomplete MCP exchange")
            body = tool_body(replies[1]["result"])
        else:
            body = json.load(output)
    return body, {"wall_ns":elapsed, "user_seconds":usage.ru_utime, "system_seconds":usage.ru_stime,
                  "max_rss_bytes":usage.ru_maxrss * (1024 if sys.platform == "linux" else 1)}


def setup(binary, root, callers, unrelated):
    bindings = make_public("coctra", root, binary, callers, unrelated, False)
    project = root / PROJECT
    graph, _ = inspect_solution(binary, project)
    nodes = graph["nodes"]
    fee = bindings["rates", "fee"]
    module, = [int(i) for i, n in nodes.items() if n["kind"] == "module" and n["name"] == "routes"]
    literal = nodes[str(nodes[str(fee)]["result"])]["right"]
    args = {"overview":{"names":["fee"]}, "apply":{"revision":graph["revision"], "edits":[{
        "op":"introduce_variant","function":fee,"literal":literal,"name":"delta","variant":"fee_with_delta",
        "caller_modules":[module]}]}}
    original = project.read_bytes()
    oracle = {}
    for tool, arguments in args.items():
        project.write_bytes(original)
        body, _ = host_call(binary, project, "shell", tool, arguments)
        native = {}
        if tool == "overview":
            if [f["id"] for f in body["roots"]] != [fee] or project.read_bytes() != original:
                raise ValueError("reference read changed the project or returned the wrong function")
        else:
            if (body["revision"] != graph["revision"] + 1
                    or body["refactorings"][0]["updated_calls"] != callers):
                raise ValueError("reference edit updated the wrong calls")
            checks = check("coctra", root, binary, callers, unrelated, True, bindings)
            clients = groups(callers, unrelated, True)
            for variant, tested in checks.items():
                if tested.keys() != clients.keys() or any(len(values) != len(INPUTS) for values in tested.values()):
                    raise ValueError("incomplete reference client checks")
                native[variant] = sum(value is True for values in tested.values() for value in values)
            if native != expected_native(callers, unrelated):
                raise ValueError("reference edit failed independent client checks")
        oracle[tool] = (body, sha(project.read_bytes()), native)
    return original, args, oracle


def expected_native(callers, unrelated):
    count = len(groups(callers, unrelated, True)) * len(INPUTS)
    return dict.fromkeys(("ordinary", "substitute_new", "substitute_old"), count)


def observe(stdout, transport, tool, arguments):
    items = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "item.completed" and isinstance(event.get("item"), dict):
            items.append(event["item"])
    answers = [i.get("text", "").strip() for i in items if i.get("type") == "agent_message"]
    actions = [i for i in items if i.get("type") not in ("agent_message","reasoning","plan","todo_list")]
    body = None
    if len(actions) == 1:
        item = actions[0]
        try:
            if transport == "mcp":
                if (item.get("type") == "mcp_tool_call" and item.get("server") == "coctra" and item.get("tool") == tool
                        and compact(item.get("arguments")) == compact(arguments) and item.get("status") == "completed"):
                    body = tool_body(item.get("result"))
            elif item.get("type") == "command_execution" and item.get("exit_code") == 0:
                tokens = shlex.split(item["command"])
                if len(tokens) == 3 and Path(tokens[0]).name in ("bash","sh","zsh") and tokens[1] in ("-c","-lc"):
                    tokens = shlex.split(tokens[2])
                if tokens[:4] == ["./coctra", "call", PROJECT, tool] and len(tokens) == 5 and compact(json.loads(tokens[4])) == compact(arguments):
                    body = json.loads(item["aggregated_output"])
        except (KeyError, ValueError, TypeError):
            pass
    return body, answers[-1:] == ["OK"], len(actions)


def agent_call(args, root, transport, tool, arguments):
    invocation = (f"the Coctra {tool} tool with arguments {compact(arguments)}" if transport == "mcp" else
                  "the shell command " + shlex.join(["./coctra","call",PROJECT,tool,compact(arguments)]))
    prompt = f"Use exactly one tool call to execute {invocation}. Finish with the single word OK. Work inside this trial workspace."
    result = agent_run(args, "coctra" if transport == "mcp" else "standard", root, prompt)
    metrics = codex_metrics(result, args.token_budget)
    body, answered, count = observe(result[1], transport, tool, arguments)
    row = {key:metrics[key] for key in ("agent_status","failure","seconds","session_sha256","input_tokens","output_tokens",
                                        "cached_input_tokens","within_token_budget","tool_calls")}
    row.update(answered_ok=answered, observed_actions=count)
    return body, row


def order(seed, scales):
    rng = random.Random(seed)
    for callers, unrelated in scales:
        for repeat in range(1, 6):
            conditions = CONDITIONS.copy()
            rng.shuffle(conditions)
            for transport, tool in conditions:
                yield callers, unrelated, repeat, transport, tool


def run_study(args):
    agent = args.mode == "agents"
    scales = [(200, 200)] if agent else SCALES
    config = {"mode":args.mode, "model":args.model if agent else None,"seed":0,"repetitions":5,
              "seconds_limit":args.seconds if agent else 30, "token_limit":args.token_budget if agent else None,
              "environment":provenance(args)}
    prior = None
    with args.report.open("x") as report:
        print(json.dumps({"config":config}), file=report, flush=True)
        for callers, unrelated, repeat, transport, tool in order(0, scales):
            if prior != (callers, unrelated):
                with tempfile.TemporaryDirectory() as seed:
                    original, requests, oracle = setup(args.binary, Path(seed), callers, unrelated)
                prior = callers, unrelated
            with tempfile.TemporaryDirectory(prefix="coctra-transport-") as temp:
                root = Path(temp).resolve()
                project = root / PROJECT
                project.write_bytes(original)
                expected, final_hash, native = oracle[tool]
                if agent:
                    (root / "coctra").symlink_to(args.binary)
                    print(repeat, transport, tool, flush=True)
                    body, row = agent_call(args, root, transport, tool, requests[tool])
                else:
                    body, row = host_call(args.binary, project, transport, tool, requests[tool])
                actual = sha(project.read_bytes()) if project.is_file() and not project.is_symlink() else None
                row.update(callers=callers, unrelated=unrelated, repetition=repeat, transport=transport, tool=tool,
                           input_sha256=sha(original), expected_sha256=final_hash, output_sha256=actual,
                           request_sha256=sha(compact(requests[tool]).encode()), expected_native_checks=native,
                           response_bytes=len(compact(body).encode()) if body is not None else None,
                           updated_calls=body["refactorings"][0]["updated_calls"] if tool == "apply" and body == expected else None,
                           response_sha256=sha(compact(body).encode()) if body is not None else None,
                           expected_response_sha256=sha(compact(expected).encode()))
                print(json.dumps(row), file=report, flush=True)


def summarize(config, rows):
    agent = config["mode"] == "agents"
    if config["mode"] not in ("host","agents") or config["seed"] != 0 or config["repetitions"] != 5:
        raise ValueError("unregistered protocol")
    if agent and (config["model"],config["seconds_limit"],config["token_limit"]) != (COMPARISON_MODEL,180,350_000):
        raise ValueError("unregistered model or budget")
    scales = [(200, 200)] if agent else SCALES
    observed = [(r["callers"], r["unrelated"], r["repetition"], r["transport"], r["tool"]) for r in rows]
    if observed != list(order(0, scales)):
        raise ValueError("incomplete or out-of-order report")
    groups, fixtures, sessions = {}, {}, set()
    for r in rows:
        scale = r["callers"], r["unrelated"]
        tool = r["tool"]
        expected = (r["request_sha256"], r["expected_response_sha256"], r["expected_sha256"])
        if any(not isinstance(h,str) or len(h)!=64 or any(c not in "0123456789abcdef" for c in h)
               for h in (*expected,r["input_sha256"])):
            raise ValueError("invalid fixture digest")
        if (fixtures.setdefault(scale,r["input_sha256"]) != r["input_sha256"]
                or fixtures.setdefault((*scale,tool),expected) != expected
                or (r["input_sha256"] == r["expected_sha256"]) != (tool == "overview")):
            raise ValueError("project or operation differs between conditions")
        ok = r["output_sha256"] == r["expected_sha256"] and r["response_sha256"] == r["expected_response_sha256"]
        if r["expected_native_checks"] != (expected_native(*scale) if tool == "apply" else {}):
            raise ValueError("missing independent checks of reference state")
        if ok and (r["updated_calls"] != (scale[0] if tool == "apply" else None) or not r["response_bytes"]):
            raise ValueError("operation evidence contradicts response digest")
        if agent:
            session = r["session_sha256"]
            if session and session in sessions:
                raise ValueError("agent session reused")
            sessions.add(session)
            counts = (r["input_tokens"], r["cached_input_tokens"], r["output_tokens"])
            usage = all(type(n) is int and n >= 0 for n in counts) and counts[1] <= counts[0]
            ok = (ok and session and usage and r["agent_status"] == 0 and not r["failure"] and r["answered_ok"]
                  and r["within_token_budget"] is True and r["tool_calls"] == r["observed_actions"] == 1
                  and r["input_tokens"] + r["output_tokens"] <= config["token_limit"])
        accepted = groups.setdefault((*scale,r["transport"],tool), [])
        if ok:
            accepted.append(r)
    measures = (("input_tokens","cached_input_tokens","output_tokens","seconds","tool_calls") if agent else
                ("wall_ns","user_seconds","system_seconds","max_rss_bytes"))
    return [{"callers":c,"unrelated":u,"transport":t,"tool":op,"accepted":len(items),"attempted":5,
             "medians":{key:statistics.median(r[key] for r in items) if items else None for key in measures}}
            for (c,u,t,op),items in sorted(groups.items())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("host","agents","summarize"))
    parser.add_argument("report", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    parser.add_argument("--codex", default="codex")
    args = parser.parse_args()
    if args.mode == "summarize":
        with args.report.open() as f:
            config = json.loads(next(f))["config"]
            print(json.dumps(summarize(config,list(map(json.loads,f))),indent=2))
    else:
        args.model, args.seconds, args.token_budget = COMPARISON_MODEL, 180, 350_000
        args.binary = args.binary.resolve()
        run_study(args)


if __name__ == "__main__":
    main()
