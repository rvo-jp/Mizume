"""Price the initial observations using pinned traces, including equal access by the controls."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from bat_paging_budget import frontier
from bat_paging_saved_checks import load, saved_checks
from bat_paging_work import WORK, call_numbers
from maintenance_ci import MEASUREMENTS
from maintenance_traces import missing_tool_calls, projected_cost


def replay(prompts, shared, replace):
    if shared & replace or not replace.issubset(range(len(prompts))):
        raise ValueError("inconsistent call selections")
    remaining = projected_cost(prompts, shared | replace)
    kept = len(prompts) - len(shared | replace)
    # Best case: deliver the observation with the initial request. Also price a
    # separate first call whose reply is retained by every remaining model call.
    return dict(removed=sorted(i+1 for i in replace), free_result=remaining,
                separate_call_256_tokens=prompts[0] + remaining + 256*kept)


def inspect_bat(root):
    _, budgets = saved_checks(root)
    projections = {}
    for run, costs in budgets.items():
        turns, _ = load(root, run, 0)
        prompts = [t["extra"]["response"]["usage"]["prompt_tokens"] for t in turns]
        work = WORK[run.split("_")[-1], 2201]
        source = {n-1 for n in call_numbers(work["source"])}
        edits = {n-1 for n in call_numbers(work["edit"])}
        # These two successful traces contain only reads and edits after the
        # established shared-free localization, setup, runs and diagnostics.
        shared = set(range(len(turns))) - (source | edits)
        if projected_cost(prompts, shared) != costs["first_with_free_checks"]:
            raise ValueError("different baseline")
        # Price *all* remaining reads whose explicit path is the old tests.
        # Some search for diagnostics or insertion sites, so this favors transfer.
        tests = {i for i in source if any("tests/" in a["command"] for a in turns[i]["extra"]["actions"])}
        priced = replay(prompts, shared, tests)
        cap = 3 * priced["free_result"] // 10
        remaining = source - tests
        limits = frontier(prompts, shared | tests, remaining)
        projections[run] = dict(shared_control=costs["first_with_free_checks"], explicit_test_reads=priced,
                                other_source_reads=len(remaining), budget_when_follow_free_for_both=cap,
                                min_further_reads=min(k for k, (low, _) in limits.items() if low <= cap),
                                any_further_reads=min(k for k, (_, high) in limits.items() if high <= cap))
    return projections


def inspect_fmt(root):
    key = "fmtlib__fmt-3272"
    cohort = json.loads((MEASUREMENTS/"maintenance-traces-gpt52.json").read_text())
    rec, = [r for r in cohort["cases"] if r["id"] == key]
    raw = (root/(key+".traj.json")).read_bytes()
    if sha256(raw).hexdigest() != rec["sha256"]:
        raise ValueError("unknown execution log")
    messages = json.loads(raw)["messages"]
    turns = [m for m in messages if m.get("usage")]
    prompts = [m["usage"]["input_tokens"] for m in turns]
    shared = set(missing_tool_calls(turns, messages)) | set(range(len(turns)-rec["export_calls"], len(turns)))
    if projected_cost(prompts, shared) != rec["shared_control"]:
        raise ValueError("different comparison cost")
    # Actual creation/execution of output examples or counting visible spaces.
    # Exclude probing private float internals (40 and 43), and keep product edits.
    public = {i-1 for i in call_numbers("37 60 62-63 74-79 85-89 94-96")}
    # Generous extra credit for code reads around the print/locale entry points,
    # even though some information in them could be required for the repair.
    extra = {i-1 for i in call_numbers("44-49 61 64-73 80-84")}
    controls = {r["id"]: r["shared_control"] for r in cohort["cases"] if r["id"].startswith("fmtlib__fmt-")}
    free_case = {**controls, key: 0}
    return dict(shared_control=rec["shared_control"],
                cohort=dict(count=len(controls), before=median(controls.values()), with_free_case=median(free_case.values())),
                report_observations=replay(prompts, shared, public),
                including_entry_point_reads=replay(prompts, shared, public | extra))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    root = cli.parse_args().root
    print(json.dumps(dict(bat=inspect_bat(root), fmt=inspect_fmt(root)), indent=2, sort_keys=True))
