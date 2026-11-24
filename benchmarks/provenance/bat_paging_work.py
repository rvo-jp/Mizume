"""Account for observed work after localization in the eight pinned successful paging traces."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import re
import subprocess
from pathlib import Path

from bat_paging_controls import HASHES, KEYS
from bat_paging_discovery import markers, screen
from maintenance_traces import projected_cost

# Reviewed model response numbers (1-based). A probe includes constructing,
# running or removing its diagnostic instrumentation in the same exchange.
# A mixed exchange retains all its work when pricing individual categories.
# "source" includes reads of old tests and reviews of the current diff.
WORK = {
    ("claude-4-5-haiku", 2201): {
        "source": "8-11 14-16 21 25-27 29-32 34 36 42-43 46",
        "history": "28", "probe": "12 23 33 41 45", "run": "13 22 24 38-40 44 48",
        "edit": "17-20 35 37", "overhead": "47 49-50",
    },
    ("claude-4-5-haiku", 3108): {
        "source": "11-13 20-22 31 45 54 59-63 68-71 73 76-78 83 86 89-90 93-94 100-101 104-106 110 115-116 120 126-127",
        "history": "14-19 32-35 37-44 46-53 55-58 79 113 118",
        "probe": "24-25 27 29 36 102-103", "run": "23 26 28 30 74-75 80-81 87-88 95-98 107-108 111-112 121-125",
        "edit": "64-67 72 82 84-85 91-92 99 109 114 117 119", "overhead": "128-130",
    },
    ("claude-4-5-opus", 2201): {
        "source": "3-4 8 14 17", "probe": "10", "run": "9 11-13 18-23",
        "edit": "5-7 15-16", "mixed": "24", "overhead": "25-27",
    },
    ("claude-4-5-opus", 3108): {
        "source": "16 18 20 22-23 25 28", "history": "3 5-11",
        "probe": "13 15", "run": "12 26-27 29-30", "edit": "21 24",
        "mixed": "4 14 17 19", "overhead": "31-33",
    },
    ("gemini-3-pro", 2201): {
        "source": "8-9 11 18-19 22-23 25 27 32", "probe": "10 12 30",
        "run": "13 17 21 28-29 31", "edit": "20 24 26", "overhead": "14-16 33-36",
    },
    ("gemini-3-pro", 3108): {
        "source": "3-6 8 15-18 20 27-29 31 38-39 41-42 44",
        "probe": "7 26 32 37", "run": "9 13 21-25 30 33-36 43",
        "edit": "19 40", "overhead": "10-12 14 45-47",
    },
    ("gemini-3-5-flash", 2201): {
        "source": "5-7 11-18 20 22 24-25 27-41 46 48 51 54",
        "probe": "42 44", "run": "8-10 23 26 43 45 49-50 52-53",
        "edit": "21 47", "overhead": "19 55-61",
    },
    ("gemini-3-5-flash", 3108): {
        "source": "13-14 18-20 25 27-28 30-33 35 38 47 49 51-52",
        "history": "16-17", "probe": "42 44-45", "run": "15 21-24 26 29 36-37 40-41 43 50",
        "edit": "34 39 48", "mixed": "46", "overhead": "53-55",
    },
}


def call_numbers(ranges):
    for interval in ranges.split():
        ends = [int(n) for n in interval.split("-")]
        if len(ends) > 2 or ends[0] > ends[-1]:
            raise ValueError(interval)
        yield from range(ends[0], ends[-1] + 1)


def account(trace, anchors, annotation):
    located = screen(trace, anchors)
    costs = [r["usage"]["prompt_tokens"] for m in trace["messages"]
             if (r := m.get("extra", {}).get("response"))]
    prefix = max(v["after_call"] for v in located["seen"].values())
    groups = {"locate": set(range(prefix))}
    for name, ranges in annotation.items():
        groups[name] = {n-1 for n in call_numbers(ranges)}
    seen = Counter(i for group in groups.values() for i in group)
    if seen != Counter(range(len(costs))):
        raise ValueError(("missing or overlapping annotations", seen - Counter(range(len(costs))),
                          Counter(range(len(costs))) - seen))
    # Give all sides free initial localization, environment and submission.
    common = groups["overhead"] | groups["locate"]
    checks = groups["probe"] | groups["run"]
    free = dict(shared=common, checks=common | checks, edits=common | groups["edit"],
                checks_and_edits=common | checks | groups["edit"])
    return dict(actions={k: dict(calls=len(v), observed_input=sum(costs[i] for i in v))
                         for k, v in sorted(groups.items())},
                remaining={k: projected_cost(costs, v) for k, v in free.items()})


# Specific source evidence, cross-checked against the repository graph. A hash
# appearing in a commit list alone does not show that the agent saw a solution.
WITNESSES = {
    ("claude-4-5-haiku", 2201): [(28, "bfac6fd85c43caf0b24ff1b9c9619d1099360a2c", "fn alias_pager_disable_long_overrides_short()")],
    ("claude-4-5-haiku", 3108): [(15, "fd6c7637e49d6ff1f7f475943685c1b3aab5c76a", '-                .overrides_with("paging")'),
                                 (113, "v0.25.0", "if extra_plain && plain_last_index > paging_last_index")],
    ("claude-4-5-opus", 3108): [(3, "fd6c7637e49d6ff1f7f475943685c1b3aab5c76a", '-                .overrides_with("paging")'),
                                (6, "c9fd0f3cf0e042c1c070e01e06bc8249b35a644a", "if extra_plain && plain_last_index > paging_last_index")],
    ("gemini-3-5-flash", 3108): [(17, "e2bf85e749d87459e3fced697af5cd9cc96eeb8c", "fn disable_pager_if_pp_flag_comes_after_paging()")],
}


def history_evidence(trace, base, history, witnesses):
    events, commands = {}, {}
    n = 0
    for message in trace["messages"]:
        if message.get("extra", {}).get("response"):
            n += 1
        if message["role"] == "assistant":
            for call in message.get("tool_calls", []):
                commands[call["id"]] = json.loads(call["function"]["arguments"])["command"]
        if message["role"] == "tool":
            command = commands[message["tool_call_id"]]
            if re.search(r"\bgit (?:-C /testbed )?(?:show|log|diff)\s", command):
                events.setdefault(n, []).append((command, message["content"]))
    result = []
    for call, requested, snippet in witnesses:
        oid = subprocess.check_output(["git", "-C", history, "rev-parse", requested + "^{commit}"], text=True).strip()
        command, = [cmd for cmd, text in events[call] if snippet in text and
                    (text.startswith("commit " + oid) or oid[:8] in text or ("show " + requested + ":") in cmd)]
        status = subprocess.run(["git", "-C", history, "merge-base", "--is-ancestor", oid, base]).returncode
        if status not in (0, 1):
            raise ValueError("unverified ancestry")
        result.append(dict(call=call, revision=oid, reachable_from_base=status == 0, command=command))
    return result


def study(root, history):
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root / "bat-tasks.json").read_text())["rows"]}
    anchors = {key: markers(root, tasks[key]) for key in KEYS}
    result = {}
    for run, digests in HASHES.items():
        model = run.split("_")[-1]
        cases = {}
        for key, digest in zip(KEYS, digests, strict=True):
            raw = (root / f"{run}-{key}.traj.json").read_bytes()
            if sha256(raw).hexdigest() != digest:
                raise ValueError("trajectory hash mismatch")
            trace = json.loads(raw)
            case = (model, int(key.split("-")[-1]))
            cases[key] = account(trace, anchors[key], WORK[case])
            cases[key]["inspected_revisions"] = history_evidence(trace, tasks[key]["base_commit"], history,
                                                                 WITNESSES.get(case, []))
        keys = cases[KEYS[0]]["remaining"]
        result[run] = dict(cases=cases, remaining_pair={k: sum(v["remaining"][k] for v in cases.values()) for k in keys})
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("git_history", type=Path)
    args = cli.parse_args()
    print(json.dumps(study(args.root, args.git_history), indent=2, sort_keys=True))
