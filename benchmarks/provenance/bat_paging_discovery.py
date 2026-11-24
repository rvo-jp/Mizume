"""Price returning two paging decision sites at task start in pairs of successful public traces."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import tarfile

from bat_paging_controls import HASHES, KEYS
from maintenance_traces import projected_cost


def markers(root, task):
    revision = task["base_commit"]
    found = {}
    with tarfile.open(root / (revision + ".tar.gz")) as archive:
        for file, pattern in (("app.rs", r"let paging_mode = match self\.matches\..*"),
                              ("clap_app.rs", r'Arg::\w+\("plain"\)')):
            path = f"src/bin/bat/{file}"
            old = archive.extractfile(f"bat-{revision}/{path}").read().decode()
            line, = [s.strip() for s in old.splitlines() if re.fullmatch(pattern, s.strip())]
            found[path] = line
    return found


def screen(trace, anchors):
    prompts, seen, commands = [], {}, {}
    for message in trace["messages"]:
        response = message.get("extra", {}).get("response")
        if response:
            prompts.append(response["usage"]["prompt_tokens"])
        if message["role"] == "assistant":
            for call in message.get("tool_calls", []):
                commands[call["id"]] = json.loads(call["function"]["arguments"])["command"]
        elif message["role"] == "tool":
            for path, snippet in anchors.items():
                if path not in seen and snippet in message["content"]:
                    command = commands[message["tool_call_id"]]
                    seen[path] = dict(after_call=len(prompts), command=command)
    if set(seen) != set(anchors) or len(prompts) != trace["info"]["model_stats"]["api_calls"]:
        raise ValueError("trace missing source or usage")
    last = max(row["after_call"] for row in seen.values())
    if not 0 < last < len(prompts):
        raise ValueError("no observed tail to price")
    return dict(seen=seen, calls=len(prompts), input=sum(prompts), tail_calls=len(prompts)-last,
                empty_summary_input=projected_cost(prompts, set(range(last))))


def study(root):
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root / "bat-tasks.json").read_text())["rows"]}
    anchors = {key: markers(root, tasks[key]) for key in KEYS}
    result = {}
    for run, hashes in HASHES.items():
        stages = {}
        for key, digest in zip(KEYS, hashes, strict=True):
            raw = (root / f"{run}-{key}.traj.json").read_bytes()
            if sha256(raw).hexdigest() != digest:
                raise ValueError("trajectory hash changed")
            stages[key] = screen(json.loads(raw), anchors[key])
        result[run] = dict(stages=stages, actual=sum(s["input"] for s in stages.values()),
                           empty_summary=sum(s["empty_summary_input"] for s in stages.values()),
                           surviving_calls=sum(s["tail_calls"] for s in stages.values()))
    return dict(old_source_lines=anchors, pairs=result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(json.dumps(study(parser.parse_args().root), indent=2, sort_keys=True))
