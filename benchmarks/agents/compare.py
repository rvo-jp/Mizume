#!/usr/bin/env python3
"""Matched Codex trials of the same native-program requirements in Mizume, Rust and C++."""

import argparse
from collections import Counter
from difflib import SequenceMatcher
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import re
import signal
import statistics
import subprocess
import sys
import tempfile
import time

from benchmarks.agents import arrays
from benchmarks.agents.workloads import (
    CHANGE, INITIAL, MODULAR_TASKS, MODULE_SCOPE, RECOVERY, RECOVERY_TASKS, SIGNATURE, TASKS,
    Case, cases, signature_seed,
)

ROOT = Path(__file__).resolve().parents[2]
MATCH_EXIT = 42
MISMATCH_EXIT = 13
MCP_SERVER = "mizume"
DELIVERY = {
    "mizume": "Work only through the configured Mizume MCP tools. Commit your solution to the project graph.",
    "rust": "Use the local file and command tools. Put the solution in solution.rs using the Rust standard library.",
    "cpp": (
        "Use the local file and command tools. Put the solution in solution.cpp using the C++20 standard library. "
        "Use std::int32_t for the exact contract types. The evaluator compiles with -fwrapv."
    ),
}
ARTIFACTS = {"mizume": "solution.spg.json", "rust": "solution.rs", "cpp": "solution.cpp"}


class BuildError(ValueError):
    def __init__(self, message, codes):
        super().__init__(message)
        self.codes = sorted(set(codes))


def run(command, cwd, timeout, input_text=None):
    started = time.perf_counter()
    with subprocess.Popen(
        command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, encoding="utf-8", errors="replace", start_new_session=True,
    ) as proc:
        try:
            out, err = proc.communicate(input_text, timeout=timeout)
            return proc.returncode, out, err, time.perf_counter() - started
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            out, err = proc.communicate()
            return None, out, err, time.perf_counter() - started


def run_python_module(module, arguments, cwd, timeout):
    # Start the benchmark's own module while keeping the child in its trial directory.
    bootstrap = (
        "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
        "runpy.run_module(sys.argv.pop(1), run_name='__main__', alter_sys=True)"
    )
    return run([sys.executable, "-I", "-c", bootstrap, ROOT, module, *arguments], cwd, timeout)


def submit(binary, graph, requests):
    data = "".join(json.dumps(request) + "\n" for request in requests)
    code, output, _, _ = run([binary, "session", graph], graph.parent, 30, data)
    if code != 0:
        raise ValueError("Mizume session did not complete the evaluator operations")
    replies = [json.loads(line) for line in output.splitlines()]
    if len(replies) != len(requests):
        raise ValueError("Mizume session did not complete the evaluator operations")
    rejected = [reply for reply in replies if not reply.get("ok")]
    if rejected:
        raise BuildError(
            "Mizume rejected the evaluator operation",
            (diagnostic["code"] for reply in rejected for diagnostic in reply["diagnostics"]),
        )
    return [reply["result"] for reply in replies]


def inspect_solution(binary, source):
    if not source.is_file():
        raise ValueError("missing solution")
    snapshot, = submit(binary, source, [{"op": "inspect"}])
    functions = {}
    for node_id, node in snapshot["nodes"].items():
        if node["kind"] == "function":
            functions.setdefault((None, node["name"]), []).append(int(node_id))
        elif node["kind"] == "module":
            for member in node["functions"]:
                function = snapshot["nodes"][str(member)]
                functions.setdefault((node["name"], function["name"]), []).append(member)
    return snapshot, functions


def build_case(arm, source, case, directory, binary, solution):
    directory.mkdir()
    output = directory / "case"
    name, values, wanted = case.function, case.args, case.expected
    arguments = ", ".join(f"arguments[{index}]" for index in range(len(values)))
    if arm == "rust":
        if not source.is_file():
            raise ValueError("missing solution")
        (directory / "solution.rs").write_bytes(source.read_bytes())
        wrapper = directory / "grader.rs"
        wrapper.write_text(
            "mod solution;\nfn main() {\n"
            "  let mut raw = std::env::args().skip(1);\n"
            f"  let mut arguments = [0_i32; {len(values)}];\n"
            "  for destination in &mut arguments {\n"
            "    *destination = raw.next().and_then(|arg| arg.parse::<i32>().ok())\n"
            "      .unwrap_or_else(|| std::process::exit(64));\n"
            "  }\n"
            "  if raw.next().is_some() { std::process::exit(64); }\n"
            f"  let ok = solution::{name}({arguments}) == {wanted}_i32;\n"
            f"  std::process::exit(if ok {{ {MATCH_EXIT} }} else {{ {MISMATCH_EXIT} }});\n}}\n"
        )
        code, _, stderr, _ = run(
            ["rustc", "--edition=2024", "--error-format=json", "-C", "opt-level=2", "-o", output, wrapper],
            directory, 30,
        )
        if code != 0:
            codes = []
            for line in stderr.splitlines():
                try:
                    diagnostic = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if diagnostic.get("level") == "error" and diagnostic.get("code"):
                    codes.append(diagnostic["code"]["code"])
            raise BuildError("Rust compilation failed", codes)
    elif arm == "cpp":
        if not source.is_file():
            raise ValueError("missing solution")
        (directory / ARTIFACTS[arm]).write_bytes(source.read_bytes())
        wrapper = directory / "grader.cpp"
        parameters = ", ".join(["std::int32_t"] * len(values))
        wrapper.write_text(
            '#include <array>\n#include <charconv>\n#include <cstdint>\n#include <string_view>\n'
            '#include "solution.cpp"\n'
            "int main(int argc, char **argv) {\n"
            f"  if (argc != {len(values) + 1}) return 64;\n"
            f"  std::array<std::int32_t, {len(values)}> arguments = {{}};\n"
            "  for (std::size_t i = 0; i < arguments.size(); ++i) {\n"
            "    const std::string_view text(argv[i + 1]);\n"
            "    const auto end = text.data() + text.size();\n"
            "    const auto parsed = std::from_chars(text.data(), end, arguments[i]);\n"
            "    if (parsed.ec != std::errc{} || parsed.ptr != end) return 64;\n"
            "  }\n"
            f"  using Contract = std::int32_t (*)({parameters});\n"
            f"  auto entry = static_cast<Contract>(&{name});\n"
            f"  return entry({arguments}) == {wanted}LL ? {MATCH_EXIT} : {MISMATCH_EXIT};\n"
            "}\n"
        )
        code, _, stderr, _ = run(
            ["clang++", "-std=c++20", "-fwrapv", "-O2", "-fno-color-diagnostics", "-o", output, wrapper],
            directory, 30,
        )
        if code != 0:
            error_lines = [line for line in stderr.splitlines() if " error:" in line]
            missing_delta = (
                len(error_lines) == 1
                and ARTIFACTS[arm] in error_lines[0]
                and ("too few arguments" in error_lines[0] or "no matching function" in error_lines[0])
                and bool(re.search(r"requires (?:2|two) arguments?, but (?:1|one) (?:was|were) provided", stderr))
            )
            raise BuildError("C++ compilation failed", ["cpp_argument_count"] if missing_delta else [])
    else:
        snapshot, functions = solution
        module, delimiter, function_name = name.partition("::")
        key = (module, function_name) if delimiter else (None, name)
        matches = functions.get(key, [])
        if len(matches) != 1:
            raise ValueError(f"expected exactly one {name} function")
        function, = matches
        signature = snapshot["nodes"][str(function)]
        types = [snapshot["nodes"][str(param)]["ty"] for param in signature["params"]]
        if types != ["i32"] * len(values) or signature["returns"] != "i32":
            raise ValueError(f"{name} has an unexpected signature")
        graph = directory / "grade.spg.json"
        graph.write_bytes(source.read_bytes())
        requests = [{"op": "begin", "revision": snapshot["revision"]}]

        def insert(kind, **fields):
            identifier = snapshot["next_id"] + len(requests) - 1
            requests.append({"op": "insert", "node": {"kind": kind, **fields}})
            return identifier

        parameters = [insert("parameter", name=f"input_{i}", ty="i32") for i in range(len(values))]
        args = [insert("read", binding=param) for param in parameters]
        actual = insert("call", function=function, args=args)
        expected = insert("i32", value=wanted)
        condition = insert("binary", op="equal", left=actual, right=expected)
        default = insert("i32", value=MISMATCH_EXIT)
        outcome = insert("let", name="outcome", ty="i32", value=default)
        matched = insert("i32", value=MATCH_EXIT)
        assignment = insert("set", binding=outcome, value=matched)
        yes = insert("block", statements=[assignment])
        no = insert("block", statements=[])
        check = insert("if", condition=condition, then_block=yes, else_block=no)
        body = insert("block", statements=[outcome, check])
        result = insert("read", binding=outcome)
        entry = insert("function", name="grader", params=parameters, body=body, returns="i32", result=result)
        # The grader has its own entry signature and cases. Strip application
        # acceptance criteria only in the scratch snapshot.
        for identifier, node in snapshot["nodes"].items():
            if node["kind"] == "requirement":
                if node.get("retained"):
                    requests.append({"op": "set_requirement_retained", "id": int(identifier), "retained": False})
                requests.append({"op": "remove", "id": int(identifier)})
        submit(binary, graph, requests + [
            {"op": "set_entry", "entry": entry},
            {"op": "commit"},
            {"op": "compile", "output": str(output)},
        ])
    return output


def build_and_grade(arm, source, directory, binary, cases):
    try:
        solution = inspect_solution(binary, source) if arm == "mizume" else None
    except ValueError as error:
        return {"cases": [], "passed": False, "build_error": str(error), "native_median_seconds": None}

    results, timings = [], []
    for index, case in enumerate(cases):
        row = {"function": case.function, "args": case.args,
               "expected_i32": case.expected, "exit": None, "passed": False}
        try:
            exe = build_case(arm, source, case, directory / f"case-{index}", binary, solution)
            command = [exe, *map(str, case.args)]
            code, _, _, _ = run(command, exe.parent, 2)
            row.update(exit=code, passed=code == MATCH_EXIT)
            if case.timed and row["passed"]:
                for _ in range(7):
                    code, _, _, elapsed = run(command, exe.parent, 2)
                    if code != MATCH_EXIT:
                        timings.clear()
                        break
                    timings.append(elapsed)
        except ValueError as error:
            row["build_error"] = str(error)
            if isinstance(error, BuildError):
                row["diagnostics"] = error.codes
        results.append(row)
    return {
        "cases": results, "passed": all(row["passed"] for row in results),
        "native_median_seconds": statistics.median(timings) if timings else None,
    }


def mizume_call(tool, status, arguments):
    step = {"tool": tool, "status": status, "diagnostics": []}
    if isinstance(arguments, dict):
        # Canonical ASCII-escaped JSON gives the same count in both client transports.
        step["argument_bytes"] = len(json.dumps(arguments, separators=(",", ":"), ensure_ascii=True))
        revision = arguments.get("revision")
        if tool in {"apply", "deliver"} and type(revision) is int and 0 <= revision < 2**32:
            step["requested_revision"] = revision
        if tool in {"apply", "deliver"} and isinstance(arguments.get("edits"), list):
            step["edit_count"] = len(arguments["edits"])
            selectors = []
            for index, edit in enumerate(arguments["edits"]):
                if isinstance(edit, dict) and edit.get("op") == "repair_literal":
                    step["requested_literal_repair"] = True
                if isinstance(edit, dict) and edit.get("op") == "repair_from_snapshot":
                    step["requested_snapshot_repair"] = True
                if isinstance(edit, dict) and edit.get("op") == "change_call_argument":
                    step.setdefault("requested_call_argument_edits", []).append(index)
                if isinstance(edit, dict) and edit.get("op") == "export_c_byte_pipelines":
                    pipelines = edit.get("pipelines")
                    if isinstance(pipelines, list):
                        step.setdefault("requested_byte_pipelines", []).append(len(pipelines))
                    if isinstance(edit.get("example_source"), dict):
                        step["requested_pipeline_examples"] = True
                if not isinstance(edit, dict) or edit.get("op") != "introduce_variant":
                    continue
                function = edit.get("function")
                literal = edit.get("literal")
                modules = edit.get("caller_modules")
                selectors.append({"edit": index, "qualified_function": isinstance(function, dict),
                                  "owner_by_name": isinstance(function, dict) and isinstance(function.get("module"), str),
                                  "literal_by_value": isinstance(literal, dict) and "value" in literal,
                                  "named_caller_modules": sum(isinstance(m, str) for m in modules)
                                      if isinstance(modules, list) else None})
            if selectors:
                step["variant_selectors"] = selectors
        if step["tool"] == "overview":
            step["filtered_by_name"] = bool(arguments.get("names"))
            step["has_cursor"] = arguments.get("after") is not None
        elif step["tool"] == "nodes":
            step["file_sizes_only"] = arguments.get("file_sizes_only") is True
            ids = arguments.get("ids", [])
            step["id_count"] = len(ids) if isinstance(ids, list) else None
            step["requested_subtree"] = arguments.get("subtree") is not None
            roots = arguments.get("subtrees", [])
            step["subtree_count"] = len(roots) if isinstance(roots, list) else None
            if arguments.get("max_depth") is not None:
                step["max_depth"] = arguments["max_depth"]
            if isinstance(arguments.get("matching"), dict) or (
                isinstance(roots, list) and any(
                    isinstance(root, dict) and isinstance(root.get("matching"), dict) for root in roots
                )
            ):
                step["matched_subtree"] = True
            if isinstance(roots, list):
                depths = [root.get("max_depth") if isinstance(root, dict) else None for root in roots]
                if any(depth is not None for depth in depths):
                    step["subtree_depths"] = depths
            step["subtree_limit"] = arguments.get("subtree_limit")
            step["requested_incoming"] = arguments.get("incoming_to") is not None
            if arguments.get("incoming_context") is True:
                step["incoming_context"] = True
            step["has_cursor"] = arguments.get("after") is not None
    return step


def record_mizume_result(step, arguments, payload, seen, last_commit):
    tool = step["tool"]
    step["diagnostics"].extend(item["code"] for item in payload.get("diagnostics", []) if "code" in item)
    offer = payload.get("byte_pipeline")
    if tool == "inspect_c_header" and isinstance(offer, dict):
        candidate = offer.get("candidate_call")
        step["offered_byte_pipeline_call"] = isinstance(candidate, dict)
        if isinstance(candidate, dict) and candidate.get("tool") == "deliver":
            step["offered_pipeline_delivery"] = True
    refactorings = payload.get("refactorings")
    if tool in {"apply", "deliver"} and isinstance(refactorings, list):
        declared = (group["declared_exports"] for group in refactorings
                    if isinstance(group, dict) and isinstance(group.get("declared_exports"), list))
        examples = sum(len(entry["examples"]) for exports in declared for entry in exports
                       if isinstance(entry, dict) and isinstance(entry.get("examples"), list))
        if examples:
            step["derived_pipeline_examples"] = examples
    if tool == "verify" and isinstance(payload.get("function_checks"), list):
        checks = payload["function_checks"]
        if all(isinstance(c, dict) and type(c.get("passed")) is bool for c in checks):
            step["function_check_count"] = len(checks)
            step["failed_function_checks"] = sum(not c["passed"] for c in checks)
        suggestions = payload.get("literal_repairs")
        if isinstance(suggestions, list):
            step["literal_repair_suggestions"] = len(suggestions)
    if tool == "recover" and step["status"] == "completed" and type(payload.get("revision")) is int:
        step["committed_revision"] = payload["revision"]
        repair = payload.get("snapshot_repair")
        if isinstance(repair, dict):
            nodes = repair.get("nodes", [repair.get("node")])
            if isinstance(nodes, list) and all(type(node) is int for node in nodes):
                step["recovered_nodes"] = nodes
        binding = payload.get("restored_c_binding")
        if isinstance(binding, dict) and all(
            type(binding.get(field)) is int for field in ("declaration", "previous_function", "restored_function")
        ):
            step["c_binding_receipt"] = True
        last_commit.clear()
        return
    if tool in {"apply", "deliver"} and step["status"] == "completed" and type(payload.get("revision")) is int:
        step["committed_revision"] = payload["revision"]
        repair = payload.get("literal_repair")
        fields = ("function", "literal", "previous", "value", "checked_examples")
        if (step.get("requested_literal_repair") and isinstance(repair, dict)
                and all(type(repair.get(key)) is int for key in fields)):
            step["literal_repair"] = {key: repair[key] for key in fields}
        historical = payload.get("snapshot_repair")
        fields = ("node", "reference_revision", "candidates", "native_trials")
        if (step.get("requested_snapshot_repair") and isinstance(historical, dict)
                and all(type(historical.get(key)) is int for key in fields)):
            step["snapshot_repair"] = {key: historical[key] for key in fields}
        migration = payload.get("verified_migration")
        if isinstance(migration, dict):
            step["verified_migration"] = {key: migration[key] for key in (
                "base_revision", "legacy", "variant", "migrated_calls", "preserved_calls", "checked_base_nodes",
                "retained_requirement"
            ) if type(migration.get(key)) is int}
        if type(payload.get("checked_calls")) is int:
            step["checked_calls"] = payload["checked_calls"]
        if tool == "deliver":
            artifact = payload.get("artifact", {})
            step["artifact_status"] = artifact.get("status")
            step["diagnostics"].extend(d["code"] for d in artifact.get("diagnostics", []) if "code" in d)
        verified = payload.get("verified_requirements")
        if isinstance(verified, list):
            step["verified_requirement_count"] = len(verified)
        last_commit.clear()
        if payload.get("refactorings"):
            updated = [item for item in payload["refactorings"] if type(item.get("updated_calls")) is int]
            if updated:
                step["propagated_calls"] = sum(item["updated_calls"] for item in updated)
            fields = ("edit", "caller", "callee", "parameter", "updated_calls")
            changes = [{k: item[k] for k in fields} for item in updated
                       if item.get("edit") in step.get("requested_call_argument_edits", ())
                       and all(type(item.get(k)) is int for k in fields)]
            if changes:
                step["call_argument_changes"] = changes
            variants = [{"variant": item["variant"], "updated_calls": item["updated_calls"]}
                        for item in updated if type(item.get("variant")) is int]
            if variants:
                step["published_variants"] = variants
            # A compact apply result deliberately omits the IDs of propagated edits.
            changes = payload.get("changes")
            if changes is not None:
                last_commit.update(revision=payload["revision"], inserted=set(changes["added"]),
                                   replaced=set(changes["updated"]), retention=set(),
                                   verified=set(verified) if isinstance(verified, list) else None)
            return
        if (isinstance(arguments, dict) and isinstance(arguments.get("edits"), list)
                and isinstance(payload.get("inserted"), list)):
            last_commit.update(revision=payload["revision"],
                               inserted={item["id"] for item in payload["inserted"]},
                               replaced={edit["id"] for edit in arguments["edits"] if edit.get("op") == "replace"},
                               retention={edit["id"] for edit in arguments["edits"]
                                          if edit.get("op") == "set_requirement_retained"},
                               verified=set(verified) if isinstance(verified, list) else None)
        return
    if step["status"] != "completed" or tool not in {"describe", "nodes", "overview"} or not isinstance(arguments, dict):
        return
    if tool == "overview" and isinstance(payload.get("nodes"), dict):
        step["overview_node_count"] = len(payload["nodes"])
    if tool == "overview" and "nodes_omitted" in payload:
        step["nodes_omitted"] = payload["nodes_omitted"]
        partial = payload.get("partial", {})
        if (isinstance(partial, dict) and isinstance(partial.get("nodes"), dict)
                and isinstance(partial.get("roots"), list)):
            step["partial_node_count"] = len(partial["nodes"])
            step["partial_root_count"] = len(partial["roots"])
    guide = payload.get("nodes") if tool == "describe" else payload.get("node_guide")
    if isinstance(guide, str):
        step["node_guide_bytes"] = len(guide.encode("utf-8"))
    revision = payload.get("revision")
    if tool == "describe":
        if not isinstance(payload.get("nodes"), str):
            return
    elif type(revision) is not int:
        return
    if tool == "nodes" and revision == last_commit.get("revision") and isinstance(payload.get("nodes"), list):
        # Count unique nodes explicitly selected by ID; subtree and incoming expansion are separate reads.
        direct = {item["id"]: item["node"]["kind"] for item in payload["nodes"]}
        inserted = len(direct.keys() & last_commit["inserted"])
        replaced = len((direct.keys() & last_commit["replaced"]) - last_commit["inserted"])
        verified = last_commit["verified"]
        step["post_commit_selection"] = {
            "revision": revision, "unique_ids": len(direct), "kinds": dict(Counter(direct.values())),
            "inserted": inserted, "replaced": replaced, "unchanged": len(direct) - inserted - replaced,
            "verified_requirements": len(direct.keys() & verified) if verified is not None else None,
        }
        retention_only = (direct.keys() & last_commit["retention"]) - last_commit["inserted"] - last_commit["replaced"]
        if retention_only:
            step["post_commit_selection"]["retention_edits"] = len(retention_only)
            step["post_commit_selection"]["unchanged"] -= len(retention_only)
    key = (revision, tool, json.dumps(arguments, sort_keys=True))
    step["repeated_read"] = key in seen
    seen.add(key)


def codex_metrics(result, token_budget, *, observe_commands=False):
    status, stdout, stderr, elapsed = result
    command_mentions = Counter()
    calls = set()
    mizume_calls = set()
    mizume_trace = []
    seen_reads = set()
    last_commit = {}
    tool_result_bytes = 0
    usage = None
    failure = None
    session = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "thread.started" and isinstance(event.get("thread_id"), str):
            session = hashlib.sha256(event["thread_id"].encode()).hexdigest()
        if event.get("type") == "turn.completed":
            usage = event.get("usage")
        if event.get("type") == "turn.failed":
            message = event.get("error", {}).get("message", "").lower()
            if "model is not supported" in message:
                failure = "unsupported_model"
            elif "rate limit" in message or "usage limit" in message:
                failure = "quota_or_rate_limit"
            else:
                failure = "turn_failed"
        if event.get("type") != "item.completed":
            continue
        item = event.get("item", {})
        if observe_commands and item.get("type") == "command_execution":
            cmd = item.get("command", "")
            for name in ("rust-analyzer", "clangd", "lsp_query.py", "cargo", "rustc", "clang++",
                         "python3", "rg", "sed", "apply_patch"):
                if name in cmd:
                    command_mentions[name] += 1
        if item.get("type") in {"command_execution", "file_change", "mcp_tool_call", "web_search"}:
            calls.add(item.get("id"))
        if item.get("type") == "mcp_tool_call" and item.get("server") == MCP_SERVER:
            mizume_calls.add(item.get("id"))
            response = item.get("result")
            arguments = item.get("arguments")
            step = mizume_call(item.get("tool"), item.get("status"), arguments)
            if isinstance(response, dict):
                step["result_bytes"] = len(json.dumps(response, ensure_ascii=False).encode())
                tool_result_bytes += step["result_bytes"]
                if isinstance(response.get("content"), list):
                    step["text_bytes"] = sum(len(part["text"].encode()) for part in response["content"]
                                             if part.get("type") == "text" and isinstance(part.get("text"), str))
                for part in response.get("content", []):
                    if part.get("type") == "text":
                        try:
                            payload = json.loads(part["text"])
                        except (KeyError, json.JSONDecodeError):
                            continue
                        if isinstance(payload, dict):
                            record_mizume_result(step, arguments, payload, seen_reads, last_commit)
            if isinstance(item.get("error"), dict):
                step["tool_error"] = str(item["error"].get("message", ""))[:1024]
            mizume_trace.append(step)
    if status is None:
        failure = "timeout"
    elif status != 0 and failure is None:
        failure = "agent_launch_or_execution_failed"
        if "Operation not permitted" in stderr:
            failure = "agent_environment_permission_denied"
    input_tokens = usage.get("input_tokens") if usage else None
    output_tokens = usage.get("output_tokens") if usage else None
    if status == 0 and failure is None and (input_tokens is None or output_tokens is None):
        failure = "missing_token_usage"
    return {
        **({"command_mentions": dict(command_mentions)} if observe_commands else {}),
        "agent_status": status, "failure": failure, "seconds": elapsed, "session_sha256": session,
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "cached_input_tokens": usage.get("cached_input_tokens") if usage else None,
        "within_token_budget": input_tokens + output_tokens <= token_budget
            if input_tokens is not None and output_tokens is not None else None,
        "tool_calls": len(calls), "mizume_calls": len(mizume_calls),
        "observed_only_mizume_tools": bool(calls) and calls == mizume_calls,
        "mizume_tool_result_bytes": tool_result_bytes,
        "mizume_trace": mizume_trace,
    }


def agent_run(args, arm, workspace, prompt, *, file_cli=False, allow_build=False,
              persist_session=False, allow_recover=False, allow_alias=False, catalog=None, mcp_env=None):
    command = [
        args.codex, "exec", "--ignore-user-config", "--json", "--skip-git-repo-check",
        "--sandbox", "workspace-write", "-C", workspace, "--model", args.model,
    ]
    if not persist_session:
        command.append("--ephemeral")
    if arm == "mizume":
        project = workspace / "solution.spg.json"
        mcp_args = ["mcp"]
        if catalog is not None:
            mcp_args.append(f"--{catalog}")
        mcp_args.append(str(project))
        server = f"mcp_servers.{MCP_SERVER}"
        command += [
            "-c", f"{server}.command=" + json.dumps(str(args.binary)),
            "-c", f"{server}.args=" + json.dumps(mcp_args),
            "-c", f"{server}.required=true",
            "-c", f'{server}.tools.apply.approval_mode="approve"',
        ]
        for key, value in (mcp_env or {}).items():
            command += ["-c", f"{server}.env.{key}=" + json.dumps(value)]
        if file_cli or allow_build:
            command += ["-c", f'{server}.tools.build.approval_mode="approve"']
        if allow_recover:
            command += ["-c", f'{server}.tools.recover.approval_mode="approve"']
        if allow_alias:
            command += ["-c", f'{server}.tools.alias_c_export.approval_mode="approve"']
        if file_cli:
            command += ["-c", f'{server}.tools.deliver.approval_mode="approve"']
    return run(command + [prompt], workspace, args.seconds)


def launch(args, arm, workspace, prompt, *, file_cli=False, delivery=None, observe_commands=False):
    if delivery is None:
        delivery = DELIVERY[arm]
        if file_cli:
            delivery += " Supply the native executable entry. The evaluator compiles the submitted artifact."
        else:
            if arm == "rust":
                delivery += " Expose the requested functions as public functions."
            delivery += "\nThe evaluator supplies an entry point. Keep functions deterministic and free of I/O."
    return codex_metrics(
        agent_run(args, arm, workspace, prompt + "\n\n" + delivery + " Work inside this trial workspace.", file_cli=file_cli),
        args.token_budget, observe_commands=observe_commands,
    )


def write_seed(arm, source, binary, unrelated, changed=False, incomplete=False, modular=False):
    write_fixture(arm, source, binary, signature_seed(unrelated, changed, incomplete, modular))


def write_fixture(arm, source, binary, fixture):
    text, requests = fixture
    if arm == "mizume":
        submit(binary, source, requests)
    else:
        source.write_text(text[arm])


def probe_incomplete(arm, source, binary, directory, modular=False):
    expected = [{"mizume": "unfilled_hole", "rust": "E0061", "cpp": "cpp_argument_count"}[arm]]
    try:
        solution = inspect_solution(binary, source) if arm == "mizume" else None
        name = "clients::secondary" if modular else "secondary"
        build_case(arm, source, Case(name, (0,), -3), directory, binary, solution)
    except BuildError as error:
        reproduced = error.codes == expected and not (directory / "case").exists()
        return {"reproduced": reproduced, "diagnostics": error.codes}
    except ValueError as error:
        return {"reproduced": False, "error": str(error)}
    return {"reproduced": False, "error": "incomplete program compiled"}


def edit_size(arm, before, after):
    if arm == "mizume":
        old = json.loads(before)["nodes"]
        new = json.loads(after)["nodes"]
        return {
            "nodes_added": len(new.keys() - old.keys()),
            "nodes_removed": len(old.keys() - new.keys()),
            "nodes_updated": sum(old[node] != new[node] for node in old.keys() & new.keys()),
        }
    adds = removes = 0
    for tag, old_start, old_end, new_start, new_end in SequenceMatcher(
        None, before.splitlines(), after.splitlines(), autojunk=False,
    ).get_opcodes():
        if tag != "equal":
            removes += old_end - old_start
            adds += new_end - new_start
    return {"lines_added": adds, "lines_removed": removes}


def prepare_handoff(arm, binary, accepted, source, grading):
    """Copy the accepted artifact and inject the same single semantic fault in each arm."""
    original_text, original_graph = arrays.seed()
    faulty_text, faulty_graph = arrays.seed(slot_bias=0)
    source.parent.mkdir()
    source.write_bytes(accepted)
    if arm == "mizume":
        (identifier, clean, faulty), = (
            (identifier, old["node"], new["node"])
            for identifier, (old, new) in enumerate(zip(original_graph, faulty_graph)) if old != new
        )
        snapshot, = submit(binary, source, [{"op": "inspect"}])
        if snapshot["nodes"].get(str(identifier)) != clean:
            raise ValueError("accepted artifact differs at the regression site")
        submit(binary, source, [
            {"op": "begin", "revision": snapshot["revision"]},
            {"op": "replace", "id": identifier, "node": faulty},
            {"op": "commit"},
        ])
    else:
        (clean, faulty), = (
            (old.encode(), new.encode())
            for old, new in zip(original_text[arm].splitlines(keepends=True), faulty_text[arm].splitlines(keepends=True))
            if old != new
        )
        if accepted.count(clean) != 1:
            raise ValueError("accepted artifact differs at the regression site")
        source.write_bytes(accepted.replace(clean, faulty, 1))

    grading.mkdir(parents=True)
    probe_cases = [case for case in arrays.cases(True, slot_bias=0) if case.args[0] in (0, 5)]
    probe = build_and_grade(arm, source, grading, binary, probe_cases)
    return {
        "parent_sha256": hashlib.sha256(accepted).hexdigest(),
        "input_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "probe": probe,
    }


def regressions(previous, result, cases, *, preserve_all=False):
    unchanged = {case.key: case.expected for case in cases if preserve_all or case.regression}
    passed_before = {
        (row["function"], row["args"]): row["expected_i32"]
        for row in previous["cases"] if row["passed"]
    }
    passed_after = {(row["function"], row["args"]) for row in result["cases"] if row["passed"]}
    return [
        {"function": name, "args": values} for name, values in sorted(passed_before)
        if unchanged.get((name, values)) == passed_before[(name, values)]
        and (name, values) not in passed_after
    ]


def trial(args, arm, workspace, grades):
    workspace.mkdir()
    filename = ARTIFACTS[arm]
    phases = {}
    handoff = args.task == arrays.HANDOFF_TASK
    first_workspace = workspace / "release" if handoff else workspace
    first_workspace.mkdir(exist_ok=True)
    source = first_workspace / filename
    array_task = args.task in (arrays.TASK, arrays.HANDOFF_TASK)
    if array_task:
        baseline, changed = arrays.cases(False), arrays.cases(True)
    else:
        baseline = cases(args.task, "initial", args.unrelated)
        changed = cases(args.task, "change", args.unrelated)
    modular = args.task in MODULAR_TASKS
    recovery = args.task in RECOVERY_TASKS
    if args.task != "arithmetic":
        baseline_directory = grades / "baseline"
        baseline_directory.mkdir(parents=True)
        baseline_source = baseline_directory / filename if recovery else source
        if array_task:
            write_fixture(arm, baseline_source, args.binary, arrays.seed())
        else:
            write_seed(arm, baseline_source, args.binary, args.unrelated,
                       changed=recovery, modular=modular)
        grade = build_and_grade(arm, baseline_source, baseline_directory, args.binary, baseline)
        phases["baseline"] = {"grade": grade, "success": grade["passed"]}
        if not grade["passed"]:
            return phases
        if recovery:
            write_seed(arm, source, args.binary, args.unrelated, incomplete=True, modular=modular)
            phases["incomplete"] = probe_incomplete(arm, source, args.binary, grades / "incomplete", modular)
            if not phases["incomplete"]["reproduced"]:
                return phases
        prompt = arrays.PROMPT if array_task else (
            (RECOVERY if recovery else SIGNATURE) + (MODULE_SCOPE if modular else "")
        )
        prompts = (("change", prompt, changed),)
        if handoff:
            prompts += (("repair", arrays.REPAIR_PROMPT, changed),)
    else:
        prompts = (("initial", INITIAL, baseline), ("change", CHANGE, changed))

    for phase, prompt, phase_cases in prompts:
        repairing = phase == "repair"
        if repairing:
            if not phases["change"]["success"]:
                break
            accepted = source.read_bytes()
            source = workspace / "handoff" / filename
            try:
                phases["handoff"] = prepare_handoff(arm, args.binary, accepted, source, grades / "handoff")
            except ValueError as error:
                phases["handoff"] = {"error": str(error)}
                break
            if not phases["handoff"]["probe"]["passed"]:
                break
        before = source.read_bytes() if phase != "initial" and source.is_file() else None
        print(f"{workspace.name} {phase}", file=sys.stderr, flush=True)
        metrics = launch(args, arm, source.parent, prompt)
        phases[phase] = metrics
        metrics["success"] = False
        if metrics["failure"] or metrics["agent_status"] != 0:
            break
        if arm == "mizume":
            applied = any(
                step["tool"] in {"apply", "deliver"} and step["status"] == "completed" and "committed_revision" in step
                for step in metrics["mizume_trace"]
            )
            metrics["structured_edit"] = applied
            if not applied and any(
                "requires approval" in step.get("tool_error", "") for step in metrics["mizume_trace"]
            ):
                metrics["failure"] = "mcp_edit_approval_required"
                break
        grades_for_phase = grades / phase
        grades_for_phase.mkdir(parents=True)
        metrics["grade"] = build_and_grade(arm, source, grades_for_phase, args.binary, phase_cases)
        metrics["success"] = (metrics["within_token_budget"] is True and metrics["grade"]["passed"]
                              and metrics.get("structured_edit", True)
                              and (arm != "mizume" or metrics["observed_only_mizume_tools"]))
        previous = (phases["change"] if repairing else phases.get("baseline", phases.get("initial", {})))
        if phase != "initial" and "grade" in previous:
            metrics["regression_cases"] = regressions(
                previous["grade"], metrics["grade"], phase_cases, preserve_all=repairing,
            )
        if before is not None and metrics["grade"]["passed"]:
            after = source.read_bytes()
            metrics["edit_size"] = edit_size(arm, before, after)
            if array_task:
                metrics["local_edit"] = arrays.local_edit(arm, before, after, repair=repairing)
                metrics["success"] &= metrics["local_edit"]
            if handoff:
                metrics["output_sha256"] = hashlib.sha256(after).hexdigest()
    return phases


def summarize(trials, *, handoff=False):
    summary = {}
    for arm in ARTIFACTS:
        selected = [trial["phases"] for trial in trials if trial["arm"] == arm]
        if not selected:
            continue
        summary[arm] = {}
        for phase in (("change", "repair") if handoff else ("initial", "change")):
            phases = [trial[phase] for trial in selected if phase in trial]
            evaluated = [result for result in phases if "grade" in result]
            successful = [result for result in evaluated if result["success"]]
            summary[arm][phase] = {
                "attempted": len(phases),
                "evaluated": len(evaluated),
                "passed_within_budget": len(successful),
                "budget_exhausted": sum(result["failure"] == "timeout" or result["within_token_budget"] is False
                                        for result in phases),
                "infrastructure_failures": sum(result["failure"] not in (None, "timeout") for result in phases),
                "regressions": sum(len(result.get("regression_cases", ())) for result in phases),
            }
            if evaluated:
                summary[arm][phase]["medians"] = {
                    metric: statistics.median(result[metric] for result in evaluated)
                    for metric in ("seconds", "input_tokens", "output_tokens", "tool_calls")
                }
                native = [result["grade"]["native_median_seconds"] for result in successful
                          if result["grade"]["native_median_seconds"] is not None]
                if native:
                    summary[arm][phase]["medians"]["native_seconds"] = statistics.median(native)
        if handoff:
            summary[arm]["handoff"] = {
                "trials": len(selected),
                "passed_both_phases": sum(t.get("repair", {}).get("success", False) for t in selected),
            }
            continue
        repairs = [
            trial for trial in selected
            if trial.get("baseline", trial.get("initial", {})).get("success") and "grade" in trial.get("change", {})
        ]
        summary[arm]["repairs"] = {
            "evaluated_after_successful_initial": len(repairs),
            "passed_within_budget": sum(trial["change"]["success"] for trial in repairs),
        }
    return summary


def version(command):
    try:
        code, stdout, _, _ = run(command, ROOT, 10)
    except FileNotFoundError:
        return None
    return stdout.splitlines()[0] if code == 0 and stdout else None


def provenance(args):
    return {
        "commit": version(["git", "rev-parse", "HEAD"]),
        "mizume_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
        "system": platform.system(),
        "release": platform.release(),
        "architecture": platform.machine(),
        "codex": version([args.codex, "--version"]),
        "rustc": version(["rustc", "--version"]),
        "clang": version(["clang", "--version"]),
        "clangxx": version(["clang++", "--version"]),
    }


def reference_array(binary, directory, arms, seed, repetitions):
    executables = {}
    timed, = (case for case in arrays.cases(True) if case.timed)
    for arm in arms:
        working = directory / arm
        working.mkdir()
        source = working / ARTIFACTS[arm]
        write_fixture(arm, source, binary, arrays.seed(True))
        solution = inspect_solution(binary, source) if arm == "mizume" else None
        executables[arm] = build_case(arm, source, timed, working / "grade", binary, solution)

    randomizer = random.Random(seed)
    timings = {arm: [] for arm in arms}
    for repetition in range(repetitions + 1):
        order = arms[:]
        randomizer.shuffle(order)
        for arm in order:
            exe = executables[arm]
            code, _, _, elapsed = run([exe, *map(str, timed.args)], exe.parent, 2)
            if code != MATCH_EXIT:
                raise ValueError(f"{arm} failed the fixed array case with status {code}")
            if repetition != 0:
                timings[arm].append(elapsed)
    return {
        "native_case_input": "argv",
        "input": timed.args,
        "expected_i32": timed.expected,
        "seed": seed,
        "repetitions": repetitions,
        "median_process_seconds": {
            arm: statistics.median(samples) for arm, samples in timings.items()
        },
        "samples_seconds": timings,
    }


def smoke(binary, directory):
    source = directory / "smoke.spg.json"
    submit(binary, source, [
        {"op": "begin", "revision": 0},
        {"op": "insert", "node": {"kind": "parameter", "name": "n", "ty": "i32"}},
        {"op": "insert", "node": {"kind": "block", "statements": []}},
        {"op": "insert", "node": {"kind": "read", "binding": 1}},
        {"op": "insert", "node": {"kind": "function", "name": "compute", "params": [1],
                                  "body": 2, "returns": "i32", "result": 3}},
        {"op": "commit"},
    ])
    rust = directory / "solution.rs"
    rust.write_text("pub fn compute(n: i32) -> i32 { n }\n")
    valid = smoke_timeout_capture(directory)
    cpp = directory / "solution.cpp"
    cpp.write_text("#include <cstdint>\nstd::int32_t compute(std::int32_t n) { return n; }\n")
    for arm, program in (("mizume", source), ("rust", rust), ("cpp", cpp)):
        good = directory / (arm + "-pass")
        bad = directory / (arm + "-fail")
        good.mkdir()
        bad.mkdir()
        positive = build_and_grade(arm, program, good, binary, [Case("compute", (n,), n) for n in (-2**31, -1, 9)])
        negative = build_and_grade(arm, program, bad, binary, [Case("compute", (9,), 265)])
        valid &= (
            positive["passed"] and not negative["passed"]
            and negative["cases"][0]["exit"] == MISMATCH_EXIT
        )
    for arm in ARTIFACTS:
        parent = directory / f"signature-{arm}"
        parent.mkdir()
        for phase in ("initial", "change"):
            workspace = parent / phase
            workspace.mkdir()
            source = workspace / ARTIFACTS[arm]
            write_seed(arm, source, binary, 64, changed=phase == "change")
            grade = build_and_grade(arm, source, workspace, binary, cases("signature", phase))
            if not grade["passed"]:
                print(f"{arm} {phase} fixture: {grade}", file=sys.stderr)
            valid &= grade["passed"]
            if phase == "initial":
                negative = workspace / "negative"
                negative.mkdir()
                mismatch = build_and_grade(
                    arm, source, negative, binary,
                    [Case("adjust", (7, -5), 2), Case("compute", (0,), 5)]
                )
                valid &= [row["passed"] for row in mismatch["cases"]] == [False, True]
        incomplete = parent / "incomplete"
        incomplete.mkdir()
        source = incomplete / ARTIFACTS[arm]
        write_seed(arm, source, binary, 0, incomplete=True)
        precondition = probe_incomplete(arm, source, binary, incomplete / "probe")
        if not precondition["reproduced"]:
            print(f"{arm} incomplete fixture: {precondition}", file=sys.stderr)
        valid &= precondition["reproduced"]
        modular = parent / "modular"
        modular.mkdir()
        source = modular / ARTIFACTS[arm]
        write_seed(arm, source, binary, 2, changed=True, modular=True)
        grade = build_and_grade(arm, source, modular, binary, cases("modules", "change", 2))
        if not grade["passed"]:
            print(f"{arm} modular fixture: {grade}", file=sys.stderr)
        valid &= grade["passed"]
        broken = parent / "modular-incomplete"
        broken.mkdir()
        source = broken / ARTIFACTS[arm]
        write_seed(arm, source, binary, 0, incomplete=True, modular=True)
        precondition = probe_incomplete(arm, source, binary, broken / "probe", modular=True)
        if not precondition["reproduced"]:
            print(f"{arm} modular incomplete fixture: {precondition}", file=sys.stderr)
        valid &= precondition["reproduced"]
        before, after = parent / "array-before", parent / "array-after"
        for location, changed in ((before, False), (after, True)):
            location.mkdir()
            source = location / ARTIFACTS[arm]
            write_fixture(arm, source, binary, arrays.seed(changed))
            selected = [
                case for case in arrays.cases(changed)
                if case.args[0] in (3, 37, arrays.MAX_EVENTS)
            ]
            grade = build_and_grade(arm, source, location, binary, selected)
            if not grade["passed"]:
                print(f"{arm} array fixture: {grade}", file=sys.stderr)
            valid &= grade["passed"]
        original = (before / ARTIFACTS[arm]).read_bytes()
        edited = (after / ARTIFACTS[arm]).read_bytes()
        valid &= arrays.local_edit(arm, original, edited)
        if arm == "mizume":
            altered = json.loads(edited)
            altered["entry"] = 4
            nonlocal_edit = json.dumps(altered).encode()
        else:
            nonlocal_edit = edited.replace(b"counters", b"changed_counters", 1)
        valid &= not arrays.local_edit(arm, original, nonlocal_edit)

        handoff = parent / "handoff" / ARTIFACTS[arm]
        transfer = prepare_handoff(arm, binary, edited, handoff, parent / "handoff-probe")
        if not transfer["probe"]["passed"]:
            print(f"{arm} handoff fixture: {transfer}", file=sys.stderr)
        broken = handoff.read_bytes()
        valid &= (transfer["probe"]["passed"]
                  and transfer["parent_sha256"] == hashlib.sha256(edited).hexdigest()
                  and transfer["input_sha256"] == hashlib.sha256(broken).hexdigest()
                  and transfer["input_sha256"] != transfer["parent_sha256"]
                  and arrays.local_edit(arm, broken, edited, repair=True)
                  and not arrays.local_edit(arm, broken, original, repair=True))
        correct_case, = (case for case in arrays.cases(True) if case.key == ("application::compute", (5,)))
        before_repair, after_repair = parent / "handoff-before", parent / "handoff-after"
        before_repair.mkdir()
        after_repair.mkdir()
        mismatch = build_and_grade(arm, handoff, before_repair, binary, [correct_case])
        repaired = build_and_grade(arm, after / ARTIFACTS[arm], after_repair, binary, [correct_case])
        valid &= (
            repaired["passed"] and mismatch["cases"][0]["exit"] == MISMATCH_EXIT
            and regressions(repaired, mismatch, [correct_case], preserve_all=True)
            == [{"function": "application::compute", "args": (5,)}]
        )
    return valid


def smoke_timeout_capture(directory):
    command = [sys.executable, "-c", (
        "import json, os, time\n"
        "tool = {'id':'read', 'type':'mcp_tool_call', 'status':'completed', 'server':'mizume', 'tool':'nodes'}\n"
        "print(json.dumps({'type':'item.completed', 'item':tool}), flush=True)\n"
        "os.write(1, b'{\\xe3')\n"
        "time.sleep(30)\n"
    )]
    metrics = codex_metrics(run(command, directory, 2), 350_000)
    valid = (metrics["failure"] == "timeout" and metrics["tool_calls"] == 1
             and metrics["mizume_calls"] == 1 and metrics["mizume_trace"][0]["tool"] == "nodes"
             and metrics["input_tokens"] is None and metrics["within_token_budget"] is None)
    if not valid:
        print(f"timeout capture: {metrics}", file=sys.stderr)
    return valid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model")
    parser.add_argument("--task", choices=(*TASKS, arrays.TASK, arrays.HANDOFF_TASK), default="arithmetic")
    parser.add_argument("--baseline", action="append", choices=("rust", "cpp", "none"),
                        help="text baseline to include; repeat to compare both, or use none (default: rust)")
    parser.add_argument("--unrelated", type=int, default=64, help="unrelated functions in seeded fixtures")
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--token-budget", type=int, default=250_000)
    parser.add_argument("--seed", type=int, default=0)
    offline = parser.add_mutually_exclusive_group()
    offline.add_argument("--smoke", action="store_true", help="test the graders without model calls")
    offline.add_argument("--reference-array", action="store_true",
                         help="time the fixed array implementations without model calls")
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    if not args.binary.is_file():
        parser.error("build Mizume or pass --binary")
    if not args.smoke and not args.reference_array and not args.model:
        parser.error("pass one pinned model for both arms with --model")
    if min(args.repetitions, args.seconds, args.token_budget) < 1:
        parser.error("repetitions, seconds and token budget must be positive")

    if args.unrelated < 0:
        parser.error("unrelated must be nonnegative")
    baselines = list(dict.fromkeys(args.baseline or ["rust"]))
    if "none" in baselines:
        if len(baselines) != 1:
            parser.error("--baseline none cannot be combined with a text baseline")
        baselines = []

    with tempfile.TemporaryDirectory(prefix="mizume-bench-") as scratch:
        directory = Path(scratch).resolve()
        if args.smoke:
            ok = smoke(args.binary, directory)
            print(json.dumps({"grader_smoke_passed": ok}))
            return 0 if ok else 1
        if args.reference_array:
            report = reference_array(args.binary, directory, ["mizume", *baselines], args.seed, args.repetitions)
            report["environment"] = provenance(args)
            print(json.dumps(report, indent=2))
            return 0
        randomizer = random.Random(args.seed)
        trials = []
        for repetition in range(args.repetitions):
            arms = ["mizume", *baselines]
            randomizer.shuffle(arms)
            for arm in arms:
                key = f"{arm}-{repetition}"
                phases = trial(args, arm, directory / key, directory / (key + "-hidden"))
                trials.append({"arm": arm, "repetition": repetition, "phases": phases})
        handoff = args.task == arrays.HANDOFF_TASK
        report = {
            "report_format": 4, "task": args.task, "baselines": baselines,
            "native_case_input": "argv",
            "unrelated_functions": args.unrelated if args.task in TASKS and args.task != "arithmetic" else None,
            "model": args.model, "seed": args.seed, "seconds_limit_per_phase": args.seconds,
            "token_budget_per_phase": args.token_budget, "trials": trials,
            "summary": summarize(trials, handoff=handoff),
            "environment": provenance(args),
        }
        print(json.dumps(report, indent=2))
        final_phase = "repair" if handoff else "change"
        return 0 if all("grade" in trial["phases"].get(final_phase, {}) for trial in trials) else 1


if __name__ == "__main__":
    sys.exit(main())
