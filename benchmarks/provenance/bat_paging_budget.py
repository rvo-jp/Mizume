"""Bound how many first-release reads must disappear when both sides get free checks."""
import argparse
import json
from pathlib import Path

from bat_paging_discovery import markers, screen
from bat_paging_saved_checks import load, saved_checks
from bat_paging_work import KEYS, WORK, call_numbers
from maintenance_traces import projected_cost


def frontier(prompts, free, reads):
    # In a kept exchange i, the net growth through prompt i+1 appears once
    # in every later kept prompt. Compute the exact extrema for each count.
    if any(b < a for a, b in zip(prompts, prompts[1:])) or free & reads:
        raise ValueError("incompatible trace")
    limits = {0: (0, 0)}
    for i in reversed(range(len(prompts))):
        if i in free:
            continue
        updated = dict(limits) if i in reads else {}
        growth = prompts[i+1] - prompts[i] if i+1 < len(prompts) else 0
        for later, (low, high) in limits.items():
            charge = prompts[0] + later * growth
            key = later + 1
            best, worst = updated.get(key, (low + charge, high + charge))
            updated[key] = min(best, low + charge), max(worst, high + charge)
        limits = updated
    return {len(prompts)-len(free)-kept: bounds for kept, bounds in limits.items()}


def run(root):
    _, budgets = saved_checks(root)
    task, = [r["row"] for r in json.loads((root / "bat-tasks.json").read_text())["rows"]
             if r["row"]["instance_id"] == KEYS[0]]
    result = {}
    for run, costs in budgets.items():
        turns, _ = load(root, run, 0)
        prompts = [t["extra"]["response"]["usage"]["prompt_tokens"] for t in turns]
        trace = json.loads((root / f"{run}-{KEYS[0]}.traj.json").read_text())
        anchors = screen(trace, markers(root, task))["seen"]
        located = max(item["after_call"] for item in anchors.values())
        groups = {k: {n-1 for n in call_numbers(v)} for k, v in WORK[run.split("_")[-1], 2201].items()}
        free = set(range(located)) | groups["overhead"] | groups["probe"] | groups["run"]
        bounds = frontier(prompts, free, groups["source"])
        n = len(groups["source"])
        if (bounds[0] != (costs["first_with_free_checks"],)*2 or
                bounds[n] != (projected_cost(prompts, free | groups["source"]),)*2):
            raise ValueError("endpoint costs differ from full replay")
        cap = 3 * bounds[0][0] // 10
        result[run] = dict(reads=n, first_only_budget=cap, best_case_count=min(k for k,v in bounds.items() if v[0] <= cap),
                           any_subset_count=min(k for k,v in bounds.items() if v[1] <= cap),
                           remaining_by_removed_count=[bounds[k] for k in range(n+1)])
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    print(json.dumps(run(cli.parse_args().root), indent=2, sort_keys=True))
