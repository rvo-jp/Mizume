"""Recover the two uncontaminated controls' first-release checks without executing logged commands."""
import ast
from hashlib import sha256
import json
import os
import re
import shlex
import subprocess

from bat_paging_controls import HASHES, KEYS
from bat_paging_work import call_numbers
from maintenance_ci import MEASUREMENTS


def load(root, run, stage):
    raw = (root / f"{run}-{KEYS[stage]}.traj.json").read_bytes()
    if sha256(raw).hexdigest() != HASHES[run][stage]:
        raise ValueError("unrecognized trace")
    messages = json.loads(raw)["messages"]
    turns = [m for m in messages if m.get("extra", {}).get("response")]
    replies = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    return turns, replies


def command(turn):
    call, = turn["tool_calls"]
    return json.loads(call["function"]["arguments"])["command"]


def saved_checks(root):
    study = json.loads((MEASUREMENTS / "bat-paging-work.json").read_text())
    suites, costs = {}, {}
    for run, report in study.items():
        if any(not item["reachable_from_base"] for case in report["cases"].values() for item in case["inspected_revisions"]):
            continue
        turns, replies = load(root, run, 0)
        checks = []
        if run.endswith("gemini-3-pro"):
            # The original marker script, its config and its successful invocation.
            script = command(turns[29])
            execution = turns[30]
            reply = replies[execution["tool_calls"][0]["id"]]
            if ('echo "--paging=always" > bat_config' not in script or './test_precedence.sh' not in command(execution)
                    or reply.splitlines().count("PASS") != 4):
                raise ValueError("missing initial configuration or successful shell test")
            for args, label in re.findall(r'^cargo run --quiet --bin bat -- (.+) test_file.txt \| grep "PAGER INVOKED" && echo "(PASS|FAIL)"', script, re.M):
                checks.append((["--paging=always"], shlex.split(args), "marker", label == "PASS"))
            priced = "30-31"
        elif run.endswith("gemini-3-5-flash"):
            for number in (42, 44):
                program, flag, code = shlex.split(command(turns[number-1]))
                if (program, flag) != ("python3", "-c"):
                    raise ValueError("unexpected recorded test authoring command")
                content, = [node.args[0].value for node in ast.walk(ast.parse(code))
                            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr == "write" and isinstance(node.args[0], ast.Constant)]
                for block in content.split("bat()")[1:]:
                    if '.env("BAT_PAGER", "echo pager-output")' not in block:
                        raise ValueError("test uses another pager")
                    args = re.findall(r'\.arg\("([^"]+)"\)', block)
                    expected, = re.findall(r'\.stdout\("([^"]*)"\)', block)
                    checks.append(([], ["--no-config", *args], "stdout", expected))
            execution = turns[49]
            reply = replies[execution["tool_calls"][0]["id"]]
            if 'test_paging_precedence' not in command(execution) or "2 passed; 0 failed" not in reply:
                raise ValueError("missing successful native tests")
            priced = "42-45 49-50"
        else:
            raise ValueError("unreviewed initial suite")
        if len(checks) != 4:
            raise ValueError("incomplete initial checks")
        suites[run] = checks
        follow, _ = load(root, run, 1)
        setup = sum(turns[n-1]["extra"]["response"]["usage"]["prompt_tokens"] for n in call_numbers(priced))
        a, b = (report["cases"][key]["remaining"]["checks"] for key in KEYS)
        cap = 3 * (a + b) // 10
        extra = follow[0]["extra"]["response"]["usage"]["prompt_tokens"]
        costs[run] = dict(check_authoring_and_run_calls=priced, observed_input_for_calls=setup,
                          first_with_free_checks=a, follow_with_free_checks=b, budget=cap,
                          first_saving_needed_if_follow_free=max(0, a-cap),
                          follow_opening_input=extra, first_saving_with_one_opening=max(0, a+extra-cap))
    return suites, costs


def observations(binary, project, work, suites):
    checks_dir = work / "old-checks"
    checks_dir.mkdir(exist_ok=True)
    (checks_dir / "test_file.txt").write_text("content\n")
    pager = checks_dir / "pager"
    pager.write_text('#!/bin/sh\necho "PAGER INVOKED"\ncat\n')
    pager.chmod(0o755)
    config = checks_dir / "config"
    results = {}
    for name, cases in suites.items():
        values = []
        for settings, args, mode, _ in cases:
            config.write_text("\n".join(settings))
            env = dict(PATH=os.defpath, HOME=str(checks_dir), BAT_CONFIG_PATH=str(config), LC_ALL="C",
                       BAT_PAGER=str(pager) if mode == "marker" else "echo pager-output")
            cwd = checks_dir if mode == "marker" else project / "tests/examples"
            argv = [*args, "test_file.txt"] if mode == "marker" else args
            result = subprocess.run([binary, *argv], env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=15)
            out = result.stdout.decode()
            observed = "PAGER INVOKED" in out if mode == "marker" else out
            values.append((result.returncode, observed))
        results[name] = values
    return results


def run_checks(binary, project, work, suites):
    actual = observations(binary, project, work, suites)
    return {name: [value == (0, case[3]) for value, case in zip(actual[name], cases, strict=True)]
            for name, cases in suites.items()}
