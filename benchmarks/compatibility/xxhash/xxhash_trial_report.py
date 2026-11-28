"""Restore, regrade and summarize the registered XXH32 repair submissions."""
import argparse
import json
from pathlib import Path
import statistics
import subprocess
import tempfile

from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.migration.migration_replay import restore, source_directory
from benchmarks.compatibility.xxhash.xxhash_handoff_grade import upstream_client
from benchmarks.compatibility.xxhash.xxhash_history_controls import CRATE_SHA
from benchmarks.compatibility.xxhash.xxhash_migration import UPSTREAM, sha
from benchmarks.compatibility.xxhash.xxhash_trials import BINARIES, PREVIEW_BINARIES, arm_for, binary_key, calibration_data, conditions, files, grade, order, prove_mcp, safe_error


def read_trials(path):
    header,*rows = map(json.loads,path.read_bytes().splitlines())
    config = header["config"]
    if config.get("study") not in (None, "historical_preview"):
        raise ValueError("unknown registered study")
    preview = config.get("study")=="historical_preview"
    if preview and config.get("allow_mcp_build") is not True:
        raise ValueError("build tool must be available in every preview arm")
    expected = {"binaries":PREVIEW_BINARIES if preview else BINARIES,"upstream":UPSTREAM,"rust_crate_sha256":CRATE_SHA,"model":COMPARISON_MODEL,
                "seconds_limit":180,"token_limit":350_000,"repetitions":5,"seed":0,"preflight":False}
    if any(config.get(k)!=v for k,v in expected.items()) or [(r["repetition"],r["condition"]) for r in rows]!=list(order(preview)):
        raise ValueError("incomplete or mismatched registered trial sequence")
    sessions = [r["session_sha256"] for r in rows if r["session_sha256"]]
    if len(sessions)!=len(set(sessions)):
        raise ValueError("reused session")
    calibration = calibration_data(preview)
    for row in rows:
        if row["passed"] and row.get("agent_status") != 0:
            raise ValueError("accepted session did not exit successfully")
        if preview:
            metrics = row["recovery_observations"]
            fields = ("reference_queries","historical_offers","matched_historical_applies")
            if (any(type(metrics.get(k)) is not int or metrics[k]<0 for k in fields)
                    or metrics["historical_offers"]>metrics["reference_queries"]
                    or metrics["matched_historical_applies"]>sum("committed_revision" in s and s["tool"]=="apply" for s in row["mizume_trace"])
                    or (row["condition"]!="after" and metrics["historical_offers"])):
                raise ValueError("invalid historical offer counts")
        if row["input_sha256"]!=calibration[row["condition"]]["input_sha256"]:
            raise ValueError("wrong initial sources")
        incoming,out = row["input_tokens"],row["output_tokens"]
        if any(v is not None and (type(v) is not int or v<0) for v in (incoming,out,row["cached_input_tokens"])):
            raise ValueError("invalid recorded token counts")
        if row["passed"] and arm_for(row["condition"])=="mizume" and not row.get("structural_edits_replayed"):
            raise ValueError("accepted graph lacks replayed structural edits")
        within = None if incoming is None or out is None else incoming+out<=config["token_limit"]
        if within!=row["within_token_budget"] or row["passed"]!=bool(
                row["failure"] is None and row["session_sha256"] and within and row.get("checks")
                and not row.get("grading_failure")):
            raise ValueError("reported budget or classification disagrees with outcomes")
    return config, rows


def summarize(rows):
    stats = {}
    fields = ("input_tokens","cached_input_tokens","output_tokens","tool_calls","seconds")
    for condition in conditions(any(r["condition"]=="with_build" for r in rows)):
        all_rows = [r for r in rows if r["condition"]==condition]
        passed = [r for r in all_rows if r["passed"]]
        usage = [r["input_tokens"] for r in all_rows if r["input_tokens"] is not None]
        stats[condition] = {
            "passed":len(passed),"total":len(all_rows),"all_observed_input_tokens":sum(usage),
            "missing_input":len(all_rows)-len(usage),
            "median_passed":{k:statistics.median(r[k] for r in passed) if passed and all(r[k] is not None for r in passed)
                             else None for k in fields},
            "used_snapshot_repair":sum(any("repair_from_snapshot" in ops for ops in r.get("successful_apply_ops",[])) for r in all_rows),
        }
    ratios = {}
    if all(s["passed"]==5 for s in stats.values()):
        for condition in ("before","after"):
            ratios[condition] = {control:stats[condition]["median_passed"]["input_tokens"]/stats[control]["median_passed"]["input_tokens"]
                                 for control in ("rust","cpp")}
    return {"by_condition":stats,"input_ratios":ratios,
            "after_within_input_target":all(r<=0.30 for r in ratios["after"].values()) if ratios else None}


def regrade(row, archives, binaries, client, root):
    condition = row["condition"]
    arm = arm_for(condition)
    binary = binaries[binary_key(condition)]
    evidence = {k:row.get(k) for k in ("condition","repetition","input_sha256","output_sha256","edits_sha256")}
    before_dir = root/"input"
    restore(archives,row["input_sha256"],before_dir)
    initial = files(before_dir)
    if not row.get("output_sha256"):
        if row["passed"]:
            raise ValueError("missing accepted submission")
        return {**evidence,"status":"no_archived_output"}
    submitted = root/"output"
    restore(archives,row["output_sha256"],submitted)
    try:
        if arm=="mizume":
            edits_dir = root/"operations"
            if not row.get("edits_sha256"):
                raise ValueError("missing recorded MCP operations")
            restore(archives,row["edits_sha256"],edits_dir)
            edits = json.loads((edits_dir/"edits.json").read_bytes())
            if [[e["op"] for e in a["edits"]] for a in edits]!=row["successful_apply_ops"]:
                raise RuntimeError("recorded edit operations disagree")
            prove_mcp(initial,files(submitted,initial),edits,binary,root/"replay")
        checks = grade(arm,submitted,binary,client,initial)
    except (ValueError,OSError,subprocess.SubprocessError,KeyError) as exc:
        reason = safe_error(exc)
        if row.get("grading_failure") != reason or row["passed"]:
            raise ValueError("replayed rejection disagrees with original grade") from exc
        return {**evidence,"status":"rejected","reason":reason}
    if checks!=row.get("checks"):
        raise ValueError("replayed public observations differ")
    return {**evidence,"status":"passed_checks","agent_passed":row["passed"],"checks":checks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report",type=Path)
    parser.add_argument("--sources",type=Path)
    parser.add_argument("--before",type=Path)
    parser.add_argument("--after",type=Path)
    parser.add_argument("--xxhash",type=Path)
    parser.add_argument("--regrade",action="store_true")
    args = parser.parse_args()
    config,rows = read_trials(args.report)
    if not args.regrade:
        print(json.dumps(summarize(rows),indent=2))
        return
    if not all((args.before,args.after,args.xxhash)):
        parser.error("regrading needs both original binaries and the pinned upstream checkout")
    binaries = {k:getattr(args,k).resolve() for k in config["binaries"]}
    if any(sha(path)!=config["binaries"][k] for k,path in binaries.items()):
        parser.error("unexpected binary")
    archives = args.sources or source_directory(args.report)
    with tempfile.TemporaryDirectory() as tmp:
        client = upstream_client(args.xxhash.resolve(),Path(tmp).resolve())
        if sha(client)!=config["client_sha256"]:
            raise ValueError("regrade must use the same independent consumer")
        print(json.dumps({"report_sha256":sha(args.report),"client_sha256":sha(client),"binaries":config["binaries"]}))
        for row in rows:
            with tempfile.TemporaryDirectory() as unit:
                print(json.dumps(regrade(row,archives,binaries,client,Path(unit).resolve())),flush=True)


if __name__ == "__main__":
    main()
