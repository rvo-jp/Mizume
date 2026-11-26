"""Claude Code transport for the file-processing benchmark."""

import hashlib
import json

from compare import ARTIFACTS, DELIVERY, MCP_SERVER, MCP_SERVER_NAMES, coctra_call, record_coctra_result, run


def metrics(execution, token_budget):
    status, stdout, stderr, elapsed = execution
    calls, replies, final = {}, {}, {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "result":
            final = event
        content = event.get("message", {}).get("content", [])
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_use":
                calls[block["id"]] = block
            elif block.get("type") == "tool_result":
                replies[block["tool_use_id"]] = block
    trace = []
    seen_reads = set()
    last_commit = {}
    for identifier, call in calls.items():
        name = call.get("name", "")
        parts = name.split("__", 2)
        if len(parts) != 3 or parts[0] != "mcp" or parts[1] not in MCP_SERVER_NAMES:
            continue
        reply = replies.get(identifier, {})
        status_name = "completed" if reply and not reply.get("is_error") else "failed"
        step = coctra_call(parts[2], status_name, call.get("input"))
        content = reply.get("content") or []
        texts = ([content] if isinstance(content, str) else
                 [item.get("text", "") for item in content if item.get("type") == "text"])
        step["result_bytes"] = sum(len(text.encode()) for text in texts)
        if isinstance(reply.get("content"), (str, list)):
            step["text_bytes"] = step["result_bytes"]
        for text in texts:
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                record_coctra_result(step, call.get("input"), payload, seen_reads, last_commit)
        trace.append(step)
    usage = final.get("usage", {})
    direct, output = usage.get("input_tokens"), usage.get("output_tokens")
    cached = usage.get("cache_read_input_tokens", 0)
    created = usage.get("cache_creation_input_tokens", 0)
    total = direct + cached + created if isinstance(direct, int) else None
    session = final.get("session_id")
    failure = None
    if status is None:
        failure = "timeout"
    elif status != 0 or final.get("is_error"):
        error = (stderr + str(final.get("result", ""))).lower()
        failure = "authentication_required" if "logged in" in error or "/login" in error else "agent_launch_or_execution_failed"
    elif total is None or not isinstance(output, int):
        failure = "missing_token_usage"
    return {
        "agent_status": status, "failure": failure, "seconds": elapsed,
        "session_sha256": hashlib.sha256(session.encode()).hexdigest() if session else None,
        "input_tokens": total, "output_tokens": output, "cached_input_tokens": cached,
        "within_token_budget": total + output <= token_budget if total is not None and isinstance(output, int) else None,
        "tool_calls": len(calls), "coctra_calls": len(trace),
        "observed_only_coctra_tools": bool(calls) and len(calls) == len(trace),
        "coctra_tool_result_bytes": sum(step["result_bytes"] for step in trace), "coctra_trace": trace,
    }


def launch(args, arm, workspace, prompt):
    command = [
        args.claude, "--print", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
        "--setting-sources", "", "--strict-mcp-config", "--model", args.model,
    ]
    if arm == "coctra":
        config = {"mcpServers": {MCP_SERVER: {"command": str(args.binary),
                    "args": ["mcp", str(workspace / ARTIFACTS[arm])]}}}
        command += ["--mcp-config", json.dumps(config), "--tools", "",
                    "--allowedTools", f"mcp__{MCP_SERVER}__*"]
    else:
        command += ["--permission-mode", "acceptEdits", "--tools", "Read,Write,Edit,Glob,Grep,Bash",
                    "--allowedTools", "Bash(rustc *)" if arm == "rust" else "Bash(clang++ *)"]
    full_prompt = (prompt + "\n\n" + DELIVERY[arm]
                   + " Supply the native executable entry. The evaluator compiles the submitted artifact. "
                     "Work inside this trial workspace.")
    return metrics(run([*command, "--", full_prompt], workspace, args.seconds), args.token_budget)
