"""Replay all previously indexed mini-agent submissions passing both fmt range tasks."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import urlopen

from bat_paging_controls import INDEX_REV, record, submission_scores
from fmt_candidate_replay import DRIVERS, run_state
from fmt_range_history import MERGES
from maintenance_ci import fmt_test_build

HASHES = {
    "20260213_mini-v2.0.0a0_gemini-3-flash": (
        "1af791a8c6ed9a5e9c1951a3aa30deac1848d265e4d556db5739dce3ea692937",
        "55df610ab4e9c1c4cc1b2980d37f8016dd1c29f8b3bc15ba93bfe4e5449e6d15"),
    "20260213_mini-v2.0.0a0_gemini-3-pro": (
        "373eecc2f3008bf80810b724358ba94301fbc7dab9bf6dcf13d6cdf22aab812b",
        "566731fc9de03333f03413a86695cb071b9ed5dedcb8f8d90dd5b47525ebdd77"),
}
TASKS = ("fmtlib__fmt-3158", "fmtlib__fmt-3863")


def run(root, fetch):
    scores = submission_scores(root, TASKS, fetch)
    passed = {name for name, rows in scores.items() if all(rows.get(k, {}).get("resolved") for k in TASKS)}
    if len(scores) != 14 or passed != set(HASHES):
        raise ValueError("check the frozen submission inventory")
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root/"fmt-tasks.json").read_text())["rows"]}
    results = {}
    references = {}
    clients = {issue: {**DRIVERS[issue], "split": DRIVERS["3158"]["split"]} for issue in ("3158", "3863")}
    for key in TASKS:
        issue = key.rsplit("-", 1)[1]
        references[issue] = {name: run_state(root, rev, clients[issue], ["c++23"]) for name, rev in
                             (("base", tasks[key]["base_commit"]), ("merge", MERGES[issue]))}
    for name in sorted(passed):
        states = {}
        models = set()
        for key, digest in zip(TASKS, HASHES[name], strict=True):
            raw = record(root/f"{name}-{key}.traj.json",
                         f"https://swe-bench-submissions.s3.amazonaws.com/multilingual/{name}/trajs/{key}/{key}.traj.json",
                         fetch)
            if sha256(raw).hexdigest() != digest:
                raise ValueError("unknown public trace")
            trace = json.loads(raw)
            turns = [m["extra"]["response"] for m in trace["messages"] if m.get("extra", {}).get("response")]
            models.update(t["model"] for t in turns)
            if (trace["info"]["exit_status"] != "Submitted" or not turns or
                    len(turns) != scores[name][key]["api_calls"] or len(turns) != trace["info"]["model_stats"]["api_calls"]):
                raise ValueError("incomplete public trace")
            url = f"https://swe-bench-submissions.s3.amazonaws.com/multilingual/{name}/logs/{key}/"
            report = record(root/f"{name}-{key}.report.json", url+"report.json", fetch)
            detail = json.loads(report)[key]
            log_path = root/f"{name}-{key}.test_output.txt"
            if fetch and not log_path.exists():
                with urlopen(url+"test_output.txt", timeout=60) as response:
                    log_path.write_bytes(response.read())
            log = log_path.read_bytes()
            if not detail["resolved"] or not detail["patch_successfully_applied"]:
                raise ValueError("score mismatch")
            groups = {}
            for group in ("FAIL_TO_PASS", "PASS_TO_PASS"):
                status = detail["tests_status"][group]
                if status["failure"] or set(status["success"]) != set(tasks[key][group]):
                    raise ValueError("incomplete graded tests")
                groups[group] = len(status["success"])
            issue = key.rsplit("-", 1)[1]
            native = run_state(root, tasks[key]["base_commit"], clients[issue], ["c++23"], trace)
            states[issue] = dict(calls=len(turns), input=sum(t["usage"]["prompt_tokens"] for t in turns),
                                 sha256=digest, native=native, graded_passes=groups, build=fmt_test_build(log.decode()),
                                 report_sha256=sha256(report).hexdigest(), log_sha256=sha256(log).hexdigest())
        if len(models) != 1:
            raise ValueError("mismatched models")
        results[name] = dict(model=models.pop(), tasks=states)
    return dict(index_revision=INDEX_REV, catalog=scores, references=references, results=results)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--fetch", action="store_true")
    args = cli.parse_args()
    print(json.dumps(run(args.root, args.fetch), indent=2, sort_keys=True))
