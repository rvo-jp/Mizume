"""Check a native file CLI comparison and emit its stage-level publication data."""

import argparse
from collections import Counter
import json
from pathlib import Path

from benchmarks.files import file_cli
from benchmarks.files import frame_filter
from benchmarks.files import hex_change
from benchmarks.files import hex_decode
from benchmarks.files import histogram
from benchmarks.files import tsv
from benchmarks.agents.compare import MATCH_EXIT
from benchmarks.files.tsv_compare import FILE_CONTRACTS, PROBED_TASKS, PROVIDED_TASKS, artifact_sha256, assess, summarize


def stage_record(row, arm, task, phase, required_cases, budget, report_format=1):
    grade = row.get("grade", {})
    cases = grade.get("cases", [])
    passed = sum(case["passed"] for case in cases)
    if grade and ([case["name"] for case in cases] != required_cases
                  or any(file_cli.case_passed(case) != case["passed"] for case in cases)
                  or grade["passed"] != (passed == len(cases))):
        raise ValueError("case coverage or native verdict does not match the workload")

    result = {key: row[key] for key in (
        "success", "failure", "session_sha256", "parent_sha256", "input_sha256", "output_sha256",
        "within_token_budget", "seconds", "input_tokens", "cached_input_tokens", "output_tokens",
        "tool_calls", "edit_size", "kept_policy", "regressions", "structured_edit", "stored_checks",
        "stored_check_failures", "mizume_calls", "observed_only_mizume_tools", "append_repeated_byte_nodes", "histogram_spg",
        "provided_initial_checks", "provided_requirement_ids", "unchanged_provided_ids",
    ) if key in row}
    for key in ("build_error", "verification_error"):
        if key in row:
            result[key] = True
    result.update(graded_cases=len(cases), passed_cases=passed, failed_cases=[
        case["name"] for case in cases if not case["passed"]
    ], native_median_seconds=grade.get("native_median_seconds"))
    if "fault_probe" in row:
        probe = row["fault_probe"]
        if file_cli.case_passed(probe) != probe["passed"]:
            raise ValueError("fault probe disagrees with the native evidence")
        result["fault_reproduced"] = probe["passed"]

    if report_format >= 2 and task in PROBED_TASKS and phase == "repair" and "kept_policy" in row:
        probe = row["policy_probe"]
        if file_cli.policy_passed(FILE_CONTRACTS[task], probe, MATCH_EXIT) != row["kept_policy"]:
            raise ValueError("policy verdict disagrees with the native comparison")
        result["policy_probe"] = probe
        result["policy_representation_preserved"] = row["policy_representation_preserved"]

    if arm == "mizume":
        trace = row.get("mizume_trace", [])
        result["mcp_tools"] = dict(Counter(step["tool"] for step in trace))
        result["mcp_result_bytes"] = {
            tool: sum(step.get("result_bytes", 0) for step in trace if step["tool"] == tool)
            for tool in result["mcp_tools"]
        }
        if any("argument_bytes" in step or "text_bytes" in step for step in trace):
            traffic = {}
            for tool in result["mcp_tools"]:
                calls = [step for step in trace if step["tool"] == tool]
                metrics = {}
                for field in ("argument_bytes", "text_bytes"):
                    samples = [step[field] for step in calls if field in step]
                    metrics[field] = sum(samples) if samples else None
                    metrics[field + "_observations"] = len(samples)
                if tool in {"apply", "deliver"}:
                    metrics["edit_counts"] = [step.get("edit_count") for step in calls]
                traffic[tool] = metrics
            result["mcp_traffic"] = traffic
        deliveries = [step.get("artifact_status") for step in trace if step["tool"] == "deliver"]
        if deliveries:
            result["artifact_statuses"] = deliveries
        reads = [step for step in trace if step["tool"] in {"overview", "nodes", "describe"}
                 and step["status"] == "completed" and not step["diagnostics"]]
        node_reads = [step for step in reads if step["tool"] == "nodes"]
        if node_reads and all("file_sizes_only" in step for step in node_reads):
            result["file_size_reads"] = sum(step["file_sizes_only"] for step in node_reads)
        result["repeated_reads"] = (sum(step["repeated_read"] for step in reads)
                                    if all("repeated_read" in step for step in reads) else None)
        selections = [step["post_commit_selection"] for step in trace if "post_commit_selection" in step]
        if selections:
            result["post_commit_selections"] = selections
        result["verified_commits"] = [step["verified_requirement_count"] for step in trace
                                      if "verified_requirement_count" in step]
        propagated = [step["propagated_calls"] for step in trace if "propagated_calls" in step]
        if propagated:
            result["propagated_calls_per_commit"] = propagated
        result["overview_node_counts"] = [step["overview_node_count"] for step in trace
                                          if "overview_node_count" in step]
        result["partial_node_counts"] = [step["partial_node_count"] for step in trace if "partial_node_count" in step]
        result["overview_omissions"] = dict(Counter(step["nodes_omitted"] for step in trace if "nodes_omitted" in step))
        result["guide_deliveries"] = dict(Counter(step["tool"] for step in trace if "node_guide_bytes" in step))
        result["guide_text_bytes"] = sum(step.get("node_guide_bytes", 0) for step in trace)
        if any(step["tool"] == "describe" and "node_guide_bytes" not in step for step in reads):
            result["guide_deliveries"] = result["guide_text_bytes"] = None
        result["diagnostics"] = dict(Counter(code for step in trace for code in step["diagnostics"]))
        if row["success"] and not (row["structured_edit"] and row["observed_only_mizume_tools"]
                                   and any("committed_revision" in step for step in trace)):
            raise ValueError("successful Mizume stage lacks a recorded MCP commit")
    if row["success"] and not (
        grade.get("passed") and row["kept_policy"] and not row.get("regressions") and row["failure"] is None
        and row["within_token_budget"] and row["input_tokens"] + row["output_tokens"] <= budget
        and row["session_sha256"] and row["output_sha256"]
        and (task not in FILE_CONTRACTS or row["stored_checks"])
        and (phase != "repair" or result.get("fault_reproduced"))
    ):
        raise ValueError("successful stage lacks required evidence")
    return result


def check_provided_starter(task, arm, starter, hashes):
    expected = FILE_CONTRACTS[task].required_checks("initial")
    cases = list(map(file_cli.manifest_case, starter["provided_initial_checks"]))
    if cases != list(map(file_cli.manifest_case, expected)):
        raise ValueError("starter acceptance conditions differ from the oracle")
    digest = starter.get("input_sha256")
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid starter artifact hash")
    if hashes.setdefault(arm, digest) != digest:
        raise ValueError("starter artifacts differ between repetitions")
    if arm != "mizume":
        return []
    ids = starter["provided_requirement_ids"]
    if (len(ids) != len(expected) or sorted(set(ids)) != ids
            or any(type(i) is not int or i < 1 for i in ids)):
        raise ValueError("invalid retained requirement IDs")
    return ids


def checked_output_write_probe(probe, workload):
    expected = list(file_cli.output_write_cases(workload))
    rows = probe["cases"]
    if len(rows) != len(expected):
        raise ValueError("incomplete output write probe")
    for row, (case, (code, content), _) in zip(rows, expected):
        if (row["name"] != case.name or row["passed"] != file_cli.case_passed(row)
                or (not row.get("timeout") and row["expected_exit"] != code)
                or (row["passed"] and row["observed_output_bytes"] != (None if content is None else len(content)))):
            raise ValueError("output write probe disagrees with the expected native evidence")
    if probe["passed"] != all(row["passed"] for row in rows):
        raise ValueError("output write probe verdict disagrees with the observations")
    return probe


def publication(report):
    task = report["task"]
    if (report["report_format"] not in (1, 2, 3) or task not in (*tsv.TASKS, *FILE_CONTRACTS)
            or (report["report_format"] >= 2 and task not in PROBED_TASKS)
            or (task in (histogram.TASK, frame_filter.TASK) and report["report_format"] < 2)
            or (report["report_format"] == 3 and task not in PROVIDED_TASKS)):
        raise ValueError("unsupported file CLI report")
    cases = [case.name for case in (FILE_CONTRACTS[task].cases() if task in FILE_CONTRACTS else tsv.cases())]
    trials = report["trials"]
    if not trials or len({(t["arm"], t["repetition"]) for t in trials}) != len(trials):
        raise ValueError("missing or duplicate trials")
    summary = summarize(trials)
    if summary != report["summary"] or assess(summary) != report["assessment"]:
        raise ValueError("summary or assessment disagrees with the recorded trials")
    provided = report["report_format"] == 3
    audit_writes = "output_write_limit_bytes" in report
    if audit_writes and report["output_write_limit_bytes"] != file_cli.WRITE_PROBE_LIMIT:
        raise ValueError("unsupported output write limit")
    if (provided and report.get("initial_conditions") != "provided") or (not provided and "initial_conditions" in report):
        raise ValueError("starter conditions disagree with the report format")
    starter_hashes = {}
    stages, sessions = [], set()
    for trial in trials:
        previous = None
        phases = trial["phases"]
        if not phases or set(phases) != set(file_cli.STAGES[:len(phases)]):
            raise ValueError("missing predecessor stage")
        starter = phases["initial"]
        if provided:
            ids = check_provided_starter(task, trial["arm"], starter, starter_hashes)
        elif "provided_initial_checks" in starter:
            raise ValueError("a provided starter must use its own report format")
        for phase in file_cli.STAGES[:len(phases)]:
            row = phases[phase]
            if provided and trial["arm"] == "mizume":
                observed = row.get("unchanged_provided_ids")
                if (row["success"] and observed is None) or (observed is not None and (
                        sorted(set(observed)) != observed or any(type(i) is not int or i not in ids for i in observed))):
                    raise ValueError("invalid retained requirement observations")
            if previous:
                if not previous["success"] or row["parent_sha256"] != previous["output_sha256"]:
                    raise ValueError("parent snapshot disagrees with accepted predecessor")
                if phase == "change" and row.get("input_sha256") != row["parent_sha256"]:
                    raise ValueError("change started from a different artifact")
                if phase == "repair" and row["success"] and row["input_sha256"] == row["parent_sha256"]:
                    raise ValueError("repair started from the accepted artifact without the fault")
            session = row.get("session_sha256")
            if session is not None:
                if session in sessions:
                    raise ValueError("an agent session was reused")
                sessions.add(session)
            record = stage_record(row, trial["arm"], task, phase, cases, report["token_budget_per_phase"],
                                  report["report_format"])
            grade = row.get("grade", {})
            if ("output_write_probe" in grade) != (audit_writes and bool(grade)):
                raise ValueError("output write observations disagree with the declared protocol")
            if "output_write_probe" in grade:
                workload = FILE_CONTRACTS[task].workload(phase) if task in FILE_CONTRACTS else tsv.workload(task, phase)
                record["output_write_probe"] = checked_output_write_probe(grade["output_write_probe"], workload)
            stages.append(dict(arm=trial["arm"], trial=trial["repetition"] + 1, phase=phase, **record))
            previous = row
        if previous["success"] and "repair" not in phases:
            raise ValueError("successful handoff is missing its successor")
    metadata = {key: report[key] for key in ("task", "agent", "model", "seed", "seconds_limit_per_phase",
                                             "token_budget_per_phase", "environment", "summary", "assessment")}
    if provided:
        metadata["initial_conditions"] = "provided"
    if audit_writes:
        metadata["output_write_limit_bytes"] = file_cli.WRITE_PROBE_LIMIT
    return {"publication_format": report["report_format"], **metadata, "stages": stages}


def hex_change_publication(records, snapshot):
    seed = records[0].get("seed_trial") if records else None
    config, *rows, verdict = records[1:] if seed is not None else records
    digest = artifact_sha256([snapshot])
    if config["input_sha256"] != digest or config["pairs"] < 1:
        raise ValueError("decoder handoff or pair count does not match")
    order = [(pair + 1, arm) for pair in range(config["pairs"]) for arm in
             (("baseline", "candidate") if pair % 2 == 0 else ("candidate", "baseline"))]
    if [(r["pair"], r["arm"]) for r in rows] != order or verdict["assessment"] != hex_change.assess(rows):
        raise ValueError("unexpected decoder trial order or verdict")
    cases = [case.name for case in hex_decode.cases()]
    sessions = set()

    def checked(row, phase):
        session = row.get("session_sha256")
        if session:
            if session in sessions:
                raise ValueError("decoder session was reused")
            sessions.add(session)
        return stage_record(row, "mizume", hex_decode.TASK, phase, cases, config["token_budget"])

    result = {**config, "seed_nodes": len(json.loads(snapshot.read_bytes())["nodes"])}
    if seed is not None:
        if not seed["success"] or seed["output_sha256"] != digest:
            raise ValueError("starting decoder was not the accepted artifact")
        result["seed_trial"] = checked(seed, "initial")
    trials = []
    for row in rows:
        if row["input_sha256"] != digest or row["parent_sha256"] != digest:
            raise ValueError("decoder change used a different handoff")
        record = checked(row, "change")
        record.update(arm=row["arm"], pair=row["pair"], trace=[
            {key: value for key, value in step.items() if key != "tool_error"}
            for step in row.get("mizume_trace", [])
        ])
        trials.append(record)
    return {**result, "trials": trials, **verdict}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--hex-change-spg", type=Path, help="check a paired decoder JSONL report against its starting graph")
    args = parser.parse_args()
    try:
        raw = args.report.read_bytes()
        if args.hex_change_spg:
            result = hex_change_publication(list(map(json.loads, raw.splitlines())), args.hex_change_spg)
        else:
            result = publication(json.loads(raw))
    except (KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"inconsistent report: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
