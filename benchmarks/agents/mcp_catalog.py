"""Measure MCP catalog delivery separately from Codex model-input tokens."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import random
import shutil
from statistics import median
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import COMPARISON_MODEL, GraphEdits, ROOT
from benchmarks.agents.compare import MCP_SERVER, agent_run, codex_metrics, run
from benchmarks.migration.migration_transport import rpc_requests, tool_body

PROFILES = ("full","standard","compact")
ANSWER_ONLY = "Reply with exactly OK. Do not use tools or inspect files."
READ_ONLY = "Call Mizume overview once. Reply with exactly REVISION=1 if the result reports revision 1."
REPETITIONS = 3


def seed(binary, project):
    project.parent.mkdir()
    e = GraphEdits()
    value = e.integer(0)
    entry = e.function("main",[],value)
    e.requests.append(dict(op="set_entry",entry=entry))
    e.node("requirement",statement="Exit successfully",targets=[entry],exit_code=0,retained=True)
    e.commit(binary,project)
    return value


def command(binary, profile):
    return [binary,"mcp", *([] if profile=="standard" else [f"--{profile}"])]


def protocol(binary, work):
    results = []
    graphs = []
    full = {}
    for profile in PROFILES:
        project = work/profile/"solution.spg.json"
        literal = seed(binary,project)
        changed = [dict(op="replace",id=literal,node=dict(kind="i32",value=1))]
        original = [dict(op="replace",id=literal,node=dict(kind="i32",value=0))]
        calls = [
            ("describe",dict(tool="apply")), ("describe",dict(tool="deliver")),
            ("deliver",dict(revision=1,edits=changed,output="result")),
            ("deliver",dict(revision=1,edits=original,output="result")),
        ]
        requests = rpc_requests(calls).decode().splitlines(keepends=True)
        list_id = 999
        requests.insert(2,json.dumps(dict(jsonrpc="2.0",method="tools/list",id=list_id))+"\n")
        code,output,error,_ = run([*command(binary,profile),project],project.parent,30,"".join(requests))
        lines = output.splitlines(keepends=True)
        events = [json.loads(line) for line in lines]
        if code or [event.get("id") for event in events]!=[1,list_id,2,3,4,5]:
            raise ValueError((profile,error[-600:]))
        descriptions = {entry["name"]:entry for entry in events[1]["result"]["tools"]}
        if profile=="full":
            full = descriptions
        for name, answer in zip(("apply","deliver"),events[2:4],strict=True):
            wanted = full[name]
            if tool_body(answer["result"])!=wanted or descriptions[name]["annotations"]!=wanted["annotations"]:
                raise ValueError("complete schema or tool permission annotation changed across catalogs")
        if (not events[4]["result"]["isError"]
                or '"acceptance_failed"' not in events[4]["result"]["content"][0]["text"]):
            raise ValueError("the invalid edit must never publish a binary")
        receipt = tool_body(events[5]["result"])
        if receipt["revision"]!=2 or receipt["artifact"]["status"]!="published":
            raise ValueError(receipt)
        child = subprocess.run([project.parent/"result"],check=True,capture_output=True,timeout=5)
        if child.stdout:
            raise ValueError("unexpected native output")
        graphs.append(sha256(project.read_bytes()).hexdigest())
        results.append(dict(profile=profile,catalog_bytes=len(lines[1].encode()),
                            full_apply_reply_bytes=len(lines[2].encode()),
                            full_deliver_reply_bytes=len(lines[3].encode()),passed=True))
    if len(set(graphs))!=1:
        raise ValueError("the catalog changed the committed graph")
    return results


def observed_reply(run_result):
    _, output, _, _ = run_result
    replies = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = event.get("item",{})
        if event.get("type")=="item.completed" and item.get("type")=="agent_message":
            replies.append(item.get("text","").strip())
    return replies


def agent_experiment(args, work):
    results = []
    rng = random.Random(718)
    startup = [list(rng.sample(("full","compact"),2)) for _ in range(REPETITIONS)]
    conditions = []
    if args.agent_phase != "use":
        conditions.extend((profile,"startup",trial) for trial, order in enumerate(startup,1) for profile in order)
    if args.agent_phase != "startup":
        conditions.extend((profile,"use",1) for profile in rng.sample(PROFILES,len(PROFILES)))
    for profile, condition, trial in conditions:
        directory = work/f"{profile}-{condition}-{trial}"
        project = directory/"solution.spg.json"
        seed(args.binary,project)
        raw = agent_run(args,"mizume",directory,ANSWER_ONLY if condition=="startup" else READ_ONLY,
                        catalog=None if profile=="standard" else profile)
        summary = codex_metrics(raw,args.token_budget)
        usage = {key:summary[key] for key in ("input_tokens","cached_input_tokens","output_tokens","tool_calls","mizume_calls")}
        replies = observed_reply(raw)
        goal = "OK" if condition=="startup" else "REVISION=1"
        tools = [step["tool"] for step in summary["mizume_trace"]]
        expected_calls = 0 if condition=="startup" else 1
        goal_met = bool(replies) and replies[-1]==goal
        is_valid = (raw[0]==0 and goal_met and summary["within_token_budget"]
                    and usage["tool_calls"]==expected_calls
                    and tools==([] if condition=="startup" else ["overview"]))
        results.append(dict(profile=profile,condition=condition,trial=trial,accepted=is_valid,exit=raw[0],
                            failure=summary["failure"],seconds=raw[3],final_reply_matched=goal_met,
                            intermediate_messages=max(0,len(replies)-1),observed_tools=tools,**usage))
        if usage["input_tokens"] is None and summary["failure"] is not None:
            break
    baselines = {profile:[row["input_tokens"] for row in results
                          if row["profile"]==profile and row["condition"]=="startup" and row["accepted"]]
                 for profile in ("full","compact")}
    medians = {name:median(data) for name,data in baselines.items() if len(data)==REPETITIONS}
    return dict(model=args.model,conditions=results,startup_input_median=medians)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--codex",help="Run the paired live Codex calibration using this executable.")
    parser.add_argument("--agent-phase",choices=("startup","use","all"),default="all")
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    args.seconds, args.model, args.token_budget = 75,COMPARISON_MODEL,150_000
    with TemporaryDirectory() as temp:
        root = Path(temp)
        if args.codex:
            pinned = root / MCP_SERVER
            shutil.copy2(args.binary,pinned)
            args.binary = pinned
        record = dict(binary_sha256=sha256(args.binary.read_bytes()).hexdigest(),protocol=protocol(args.binary,root))
        if args.codex:
            record["agent"] = agent_experiment(args,root)
        print(json.dumps(record,indent=2))


if __name__=="__main__":
    main()
