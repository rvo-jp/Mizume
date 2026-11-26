"""Verify API migration handoffs and summarize the observed development costs of one scale."""

import argparse
import json
import random
import statistics
from pathlib import Path

from benchmarks.migration.api_migration import COMPARISON_MODEL, INPUTS
from benchmarks.agents.compare import ARTIFACTS


def is_digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def public_edit_observation(trace):
    """Use completion-event order; concurrent tool requests may already have been in flight."""
    for index, step in enumerate(trace):
        if step.get("committed_revision") is None or not step.get("published_variants"):
            continue
        reads = {"nodes", "overview"}
        return {
            "revision": step["committed_revision"], "updated": [v["updated_calls"] for v in step["published_variants"]],
            "preceding_reads": sum(s.get("tool") in reads for s in trace[:index]),
            "preceding_refusals": sum(s.get("status") == "failed" for s in trace[:index]),
            "subsequent_reads": sum(s.get("tool") in reads for s in trace[index+1:]),
            "subsequent_refusals": sum(s.get("status") == "failed" for s in trace[index+1:]),
            "selectors": step.get("variant_selectors"),
        }
    return None


def first_edit(row):
    trace = row.get("mizume_trace", [])
    for index, step in enumerate(trace):
        if step["tool"] in ("apply", "deliver"):
            return {"preceding_tools": [s["tool"] for s in trace[:index]],
                    "requested_revision": step.get("requested_revision"),
                    "used_starting_revision": step.get("requested_revision") == row["starting_revision"],
                    "committed": "committed_revision" in step, "diagnostics": step["diagnostics"]}
    return None


def summarize(config, rows):
    pilot = config["mode"] == "pilot"
    repetitions = 1 if pilot else 5
    if config["mode"] not in {"pilot", "comparison"} or config["repetitions"] != repetitions:
        raise ValueError("unexpected trial mode or repetition count")
    if not pilot and config.get("model") != COMPARISON_MODEL:
        raise ValueError("comparison model differs from the registered model")
    if (config["callers"] not in (2, 32, 200) or config["unrelated"] not in (0, 200)
            or config["seed"] != 0 or config["seconds_limit"] != 180 or config["token_limit"] != 350_000):
        raise ValueError("unexpected scale or budgets")
    scenario = config.get("scenario", "internal")
    if scenario not in ("internal", "public"):
        raise ValueError("unexpected migration scenario")
    public = scenario == "public"
    handshake = "handshake_binaries" in config
    conditions = list(ARTIFACTS)
    if handshake:
        from benchmarks.agents.handshake_calibration import BINARIES
        from benchmarks.recovery.recovery_examples import starting_examples, starting_values
        if ((scenario, pilot, config["callers"], config["unrelated"]) != ("public", False, 200, 200)
                or config["handshake_binaries"] != BINARIES or config["environment"]["mizume_sha256"] != BINARIES["after"]):
            raise ValueError("unexpected initialization comparison settings")
        conditions = ["before", "after", "rust", "cpp"]
        cases = starting_examples(config["callers"], config["unrelated"])
        expected = [case[-1] for case in cases]
    phases = ("migration", "recovery") if public else ("uniform", "exception")
    groups = {"legacy", "adjustable", "routes"}
    if config["unrelated"]:
        groups.add("reserves")
    required = ({f"{variant}.{group}" for variant in ("ordinary", "substitute_new", "substitute_old")
                 for group in groups} if public else {"ordinary","substituted"})
    starters, sessions = {}, set()
    rng = random.Random(config["seed"])
    cursor = 0
    summaries = {arm: {"completed": 0, "failed_stages": [], "observed_input_tokens_all_attempts": 0,
                       "stages_missing_input_usage": 0, "completed_costs": []} for arm in conditions}
    for repetition in range(1, repetitions + 1):
        order = conditions.copy()
        rng.shuffle(order)
        for condition in order:
            arm = "mizume" if condition in ("before", "after") else condition
            prior = None
            costs = {"input_tokens": 0, "output_tokens": 0, "seconds": 0, "tool_calls": 0}
            summary = summaries[condition]
            for phase in phases:
                if cursor >= len(rows):
                    raise ValueError(f"incomplete trial log at {arm}/{repetition}/{phase}")
                row = rows[cursor]
                cursor += 1
                if (row["arm"], row["repetition"], row["phase"]) != (arm, repetition, phase):
                    raise ValueError("unexpected trial order")
                if handshake and (row["condition"] != condition or row["binary_sha256"] !=
                                  BINARIES["before" if condition == "before" else "after"]):
                    raise ValueError("unexpected condition or executable")
                if public and arm == "mizume" and phase == "migration":
                    observed = public_edit_observation(row.get("mizume_trace", []))
                    summary.setdefault("first_public_edits", []).append({"repetition": repetition, "observation": observed})
                seed = row["input_sha256"]
                original = row.get("handoff_sha256") if phase == "recovery" else seed
                if not is_digest(seed) or original != (starters.setdefault(arm, seed) if prior is None else prior):
                    raise ValueError("starter or handoff hash differs")
                if phase == "recovery":
                    setup_failed = row["failure"] in ("injection_unavailable", "fault_check_failed")
                    if setup_failed:
                        if (row.get("session_sha256") is not None or row.get("checks") or row.get("output_sha256") is not None
                                or row.get("fault_checks") is not None or row["agent_status"] is not None
                                or any(row[k] != 0 for k in ("input_tokens","output_tokens","tool_calls","seconds"))):
                            raise ValueError("injection failure includes agent observations")
                    else:
                        expected_fault = {group: [group != "legacy"] * len(INPUTS) for group in groups}
                        observed = row.get("fault_checks", {})
                        if (seed == prior or observed != expected_fault
                                or any(type(v) is not bool for items in observed.values() for v in items)):
                            raise ValueError("missing evidence for the isolated legacy regression")
                session = row.get("session_sha256")
                if session is not None:
                    if not is_digest(session) or session in sessions:
                        raise ValueError("invalid or reused agent session")
                    sessions.add(session)
                for name in ("input_tokens", "output_tokens", "tool_calls"):
                    value = row[name]
                    if (value is not None or name == "tool_calls") and (type(value) is not int or value < 0):
                        raise ValueError(f"invalid usage for {name}")
                within_limit = None
                if row["input_tokens"] is not None and row["output_tokens"] is not None:
                    within_limit = row["input_tokens"] + row["output_tokens"] <= config["token_limit"]
                if row["within_token_budget"] is not within_limit:
                    raise ValueError("token budget flag differs from recorded usage")
                if row["input_tokens"] is not None:
                    summary["observed_input_tokens_all_attempts"] += row["input_tokens"]
                else:
                    summary["stages_missing_input_usage"] += 1
                checks = row.get("checks")
                if checks is not None and (set(checks) != required or any(
                        not isinstance(group, list) or len(group) != len(INPUTS) or any(type(v) is not bool for v in group)
                        for group in checks.values())):
                    raise ValueError("incomplete native observations")
                passed = bool(checks and all(all(group) for group in checks.values()) and session and row["agent_status"] == 0
                              and row["within_token_budget"] and not row["failure"] and not row.get("grading_failure")
                              and (arm != "mizume" or (row["observed_only_mizume_tools"]
                                   and any("committed_revision" in step for step in row["mizume_trace"]))))
                if handshake:
                    if row["failure"] not in ("fault_check_failed", "injection_unavailable"):
                        start = row["starting_examples"]
                        if start != starting_values(cases, phase) or any(type(v) is not int for v in start):
                            raise ValueError("starting examples disagree with the registered task")
                        if arm == "mizume":
                            if type(row["starting_revision"]) is not int or not 0 <= row["starting_revision"] < 2**32:
                                raise ValueError("invalid starting revision")
                            summary.setdefault("first_edits", []).append({"phase": phase, "repetition": repetition,
                                                                         "observation": first_edit(row)})
                    values = row.get("example_results")
                    passed = bool(passed and row.get("examples_preserved") is True and values == expected
                                  and all(type(v) is int for v in values))
                if passed != row["passed"]:
                    raise ValueError("stage verdict disagrees with recorded evidence")
                if not passed:
                    summary["failed_stages"].append({"repetition": repetition, "phase": phase})
                    break
                if (not is_digest(row["output_sha256"]) or row["input_tokens"] + row["output_tokens"] > config["token_limit"]
                        or row["seconds"] < 0):
                    raise ValueError("accepted stage lacks a valid artifact or budget")
                prior = row["output_sha256"]
                for metric in costs:
                    costs[metric] += row[metric]
            else:
                summary["completed"] += 1
                summary["completed_costs"].append(costs)
    if cursor != len(rows):
        raise ValueError("unexpected extra stages")
    paired_change = None
    if handshake and all(summaries[c]["completed"] == repetitions for c in ("before", "after")):
        paired_change = [b["input_tokens"] - a["input_tokens"] for a, b in
                         zip(summaries["before"]["completed_costs"], summaries["after"]["completed_costs"], strict=True)]
    for name, arm in summaries.items():
        arm["phase_costs"] = {}
        for phase in phases:
            records = [r for r in rows if (r["condition"] if handshake else r["arm"], r["phase"]) == (name, phase)]
            accepted = [r for r in records if r["passed"]]
            medians = {}
            for metric in ("input_tokens", "cached_input_tokens", "output_tokens", "seconds", "tool_calls"):
                values = [r.get(metric) for r in accepted]
                medians[metric] = statistics.median(values) if values and None not in values else None
            arm["phase_costs"][phase] = {
                "stages_recorded": len(records), "accepted": len(accepted),
                "setup_failures": sum(r["failure"] in ("injection_unavailable", "fault_check_failed") for r in records),
                "observed_input_tokens_all_attempts": sum(r["input_tokens"] or 0 for r in records),
                "missing_input_usage": sum(r["input_tokens"] is None for r in records),
                "median_accepted": medians if accepted else None,
            }
        completed = arm.pop("completed_costs")
        arm["median_complete"] = ({key: statistics.median(t[key] for t in completed) for key in completed[0]}
                                  if completed and (not handshake or len(completed) == repetitions) else None)
    if pilot:
        verdict = {"status": "pilot"}
    elif any(s["completed"] != 5 for s in summaries.values()):
        verdict = {"status": "insufficient_completed_trials"}
    elif config["callers"] != 200:
        verdict = {"status": "scaling_observation"}
    else:
        graph_tokens = summaries["after" if handshake else "mizume"]["median_complete"]["input_tokens"]
        targets = {arm: graph_tokens <= .30 * summaries[arm]["median_complete"]["input_tokens"]
                   for arm in ("rust", "cpp")}
        verdict = {"status": "evaluated_input_cost", "within_input_target_by_baseline": targets}
    if handshake:
        verdict["paired_input_change_after_minus_before"] = paired_change
    return {"config": config, "stages_recorded": cursor, "summary": summaries, "assessment": verdict}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    with args.report.open() as source:
        config = json.loads(next(source))["config"]
        print(json.dumps(summarize(config, [json.loads(line) for line in source]), indent=2))


if __name__ == "__main__":
    main()
