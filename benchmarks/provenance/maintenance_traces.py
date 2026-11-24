"""Offline cost screen for the bat and fmt cohorts of a frozen public submission."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from statistics import median

RUN = "20260220_mini-v2.0.0_gpt-5-2-codex"
INDEX_BLOB = "fece531be02c08279751eb95f06eec7bad58a9e9"
PROJECTS = ("sharkdp__bat", "fmtlib__fmt")


def projected_cost(prompts, removed):
    """Remove marked exchanges and their observed net context growth in later prompts."""
    if any(b < a for a, b in zip(prompts, prompts[1:])):
        raise ValueError("context shrank; additive replay model is inapplicable")
    saved_history = total = 0
    for i, size in enumerate(prompts):
        if i not in removed:
            total += size - saved_history
        elif i + 1 < len(prompts):
            saved_history += prompts[i + 1] - size
    return total


def is_export(command):
    # Only the four readback forms and direct diff redirection present in this cohort.
    if command in {"cat patch.txt", "wc -l patch.txt && head -n 40 patch.txt",
                   "sed -n '1,200p' patch.txt"}:
        return True
    return bool(re.fullmatch(r"git diff -- (?:[\w./-]+ )+> patch.txt", command))


def missing_tool_calls(turns, messages):
    replies = {m["call_id"]: m["extra"]["raw_output"] for m in messages if m.get("type") == "function_call_output"}
    missing = {}
    for i, turn in enumerate(turns):
        group = turn["extra"]["actions"]
        if len(group) == 1:
            action = group[0]
            output = replies.get(action["tool_call_id"], "")
            match = re.fullmatch(r"bash: line 1: (rg|apply_patch|python): command not found\s*", output)
            if match and action["command"].split()[:1] == [match[1]]:
                missing[i] = match[1]
    return missing


def inspect(path, metadata):
    data = path.read_bytes()
    trace = json.loads(data)
    messages = trace["messages"]
    turns = [m for m in messages if m.get("usage")]
    stats = trace["info"]["model_stats"]
    if not (len(turns) == stats["api_calls"] == metadata["api_calls"]) or not turns:
        raise ValueError("incomplete sequence")
    if any(m["model"] != "gpt-5.2-codex" for m in turns):
        raise ValueError("different model")
    actions = [t["extra"]["actions"] for t in turns]
    commands = [[action["command"] for action in group] for group in actions]
    # On this frozen cohort the first patch attempt or creation of the standalone
    # C++ driver ends initial inspection. Guard against a different trace layout.
    boundary = next(i for i, group in enumerate(commands)
                    if any(c.startswith(("apply_patch ", "cat <<")) for c in group))
    for group in commands[:boundary]:
        if not group or any(not re.match(r"^(ls|rg|grep|sed -n|head|nl|env|cat) ", c.strip() + " ")
                            or "\n" in c or " > " in c for c in group):
            raise ValueError(f"review inspection boundary: {path.name}")
    missing = missing_tool_calls(turns, messages)
    export = set()
    if trace["info"]["exit_status"] == "Submitted":
        start = next(i for i, group in enumerate(commands) if any(
            re.fullmatch(r"git diff [^\n>]+> patch.txt", c) for c in group))
        if commands[-1] != ["echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt"]:
            raise ValueError("inspect final submission")
        for group in commands[start:-1]:
            if not all(is_export(c) for c in group):
                raise ValueError("additional work during export")
        export.update(range(start, len(turns)))
    prompts = [t["usage"]["input_tokens"] for t in turns]
    shared = set(missing) | export
    reference = projected_cost(prompts, shared)
    both = shared | set(range(boundary))
    tail = len(turns) - len(both)
    # One request to obtain a capsule. Its answer remains in the tail's context.
    if not tail:
        raise ValueError("no non-inspection calls remain")
    empty = prompts[0] + projected_cost(prompts, both)
    return dict(id=trace["instance_id"], sha256=hashlib.sha256(data).hexdigest(),
                resolved=metadata["resolved"], calls=len(turns), input=sum(prompts),
                cached=sum(t["usage"]["input_tokens_details"]["cached_tokens"] for t in turns),
                inspection_calls=boundary, missing_tools=dict(Counter(missing.values())),
                export_calls=len(export), tail_calls=tail, first_input=prompts[0], shared_control=reference,
                empty_capsule=empty, max_capsule_tokens=(3*reference - 10*empty)//(10*tail))


def report(root):
    raw = (root / "index.json").read_bytes()
    if hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest() != INDEX_BLOB:
        raise ValueError("unexpected submission index")
    cases = []
    for name, meta in sorted(json.loads(raw).items()):
        if name.rsplit("-", 1)[0] in PROJECTS:
            row = inspect(root / f"{name}.traj.json", meta)
            if row["id"] != name:
                raise ValueError("unexpected instance")
            cases.append(row)
    groups = {}
    for project in PROJECTS:
        rows = [r for r in cases if r["id"].rsplit("-", 1)[0] == project]
        costs = [r["shared_control"] for r in rows]
        projections = {}
        for size in (0, 256, 1024):
            reduced = [r["empty_capsule"] + size*r["tail_calls"] for r in rows]
            projections[size] = dict(ratio_of_medians=median(reduced)/median(costs),
                                     within_budget=sum(10*a <= 3*b for a,b in zip(reduced,costs,strict=True)))
        groups[project] = dict(n=len(rows), resolved=sum(bool(r["resolved"]) for r in rows),
                               median_input=median(r["input"] for r in rows), median_shared_control=median(costs),
                               projections=projections)
    return dict(run=RUN, index_git_blob=INDEX_BLOB, cases=cases, projects=groups)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    print(json.dumps(report(cli.parse_args().root), indent=2, sort_keys=True))
