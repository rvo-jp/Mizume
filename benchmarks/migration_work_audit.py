"""Recount the work visible to the agent in the six frozen public migration cells."""
from collections import Counter
import hashlib
import json
from pathlib import Path
from statistics import median


def audit(root):
    release = "24beab7"
    index = json.loads((root / f"public-migration-scales-{release}.json").read_text())
    remaining = {cell["report_sha256"] for cell in index["cells"]}
    operations = {phase: Counter() for phase in ("migration", "recovery")}
    attempts = Counter()
    stages = Counter()
    windows = {phase: Counter() for phase in operations}
    full = {}
    for path in sorted(root.glob(f"public-migration-comparison-codex-{release}*.jsonl")):
        blob = path.read_bytes()
        digest = hashlib.sha256(blob).hexdigest()
        if digest not in remaining:
            continue
        remaining.remove(digest)
        header, *rows = map(json.loads, blob.splitlines())
        config = header["config"]
        for row in rows:
            arm, phase = row["arm"], row["phase"]
            stages[arm] += 1
            if (config["callers"], config["unrelated"]) == (200, 200):
                if not row["passed"]:
                    raise ValueError("counterfactual budget needs complete primary pairs")
                full.setdefault((arm, row["repetition"]), {})[phase] = row["input_tokens"]
            if arm != "mizume":
                continue
            trace = row["mizume_trace"]
            if len(trace) != row["tool_calls"] or not row["observed_only_mizume_tools"]:
                raise ValueError("incomplete tool trace")
            writes = [i for i, e in enumerate(trace) if e.get("committed_revision") is not None]
            if len(writes) != 1:
                raise ValueError("phase needs a unique commit for before/after counts")
            commit, = writes
            attempts[phase] += 1
            operations[phase].update(e["tool"] for e in trace)
            windows[phase].update(before=commit, after=len(trace) - commit - 1)
    if remaining or stages != {"mizume": 60, "rust": 60, "cpp": 60}:
        raise ValueError("missing a frozen comparison cell")
    controls = {arm: median(sum(phases.values()) for (a, _), phases in full.items() if a == arm)
                for arm in ("rust", "cpp")}
    stages_only = {phase: sorted(p[phase] for (arm, _), p in full.items() if arm == "mizume")
                   for phase in operations}
    return dict(sessions=stages, mizume_phases=attempts, calls=operations, relative_to_commit=windows,
                primary_control_medians=controls, primary_mizume_single_phase_inputs=stages_only)


if __name__ == "__main__":
    print(json.dumps(audit(Path(__file__).resolve().parents[1] / "docs/measurements"),
                     indent=2, sort_keys=True))
