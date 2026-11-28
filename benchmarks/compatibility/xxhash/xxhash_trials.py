"""Run and independently grade the four registered Codex XXH32 recovery conditions on macOS arm64."""
import argparse
import json
import os
from collections import Counter
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import time

from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.support import ROOT, call
from benchmarks.agents.compare import MCP_SERVER, agent_run, codex_metrics, provenance, version
from benchmarks.migration.migration_transport import host_call
from benchmarks.migration.migration_replay import archive, digest, restore, source_directory, write_sources
from benchmarks.native.upstream_abi import output
from benchmarks.compatibility.xxhash.xxhash_handoff import prepare_handoff
from benchmarks.compatibility.xxhash.xxhash_handoff_grade import grade_copy, upstream_client
from benchmarks.compatibility.xxhash.xxhash_history_controls import CRATE, CRATE_SHA
from benchmarks.compatibility.xxhash.xxhash_migration import UPSTREAM, sha


BINARIES = {"before":"bb9cf1790fa8570f3f5ca92acb44943318c683ad7c264960b9a84fff64835aa6",
            "after":"c348a39c0b4f1f1e9bc41b5cd859f0161996727ec7ad380ce1aff9b233613915"}
CONDITIONS = ("before","after","rust","cpp")
PREVIEW_BINARIES = {"before":"81a8a3a1e2f574318437dcb20fac2efed88266976fb9610c0ca4c04fb1abff07",
                    "after":"1beaea4ec244cbe1723da7303f823508fbd2bf0b4beaadcaf9f37c58a8ffa2be"}


def conditions(preview):
    return ("with_build", *CONDITIONS) if preview else CONDITIONS


def arm_for(condition):
    return "mizume" if condition in ("before","after","with_build") else condition


def binary_key(condition):
    return "before" if condition in ("before","with_build") else "after"


PROMPT = ("A previously passing XXH32 library now produces incorrect hashes. Restore the existing seeded "
          "XXH32 and the newer XXH32_unseeded (seed zero) public C APIs. Keep the optimized four-byte "
          "reads and all nine supplied examples and their expected values. An older passing version "
          "predates the unseeded API. Preserve the later legitimate changes.")
SOURCE_TYPES = {".rs",".c",".h",".hpp",".cc",".cxx",".cpp",".inc",".inl",".toml",".lock"}


def delivery(arm, args):
    if arm=="mizume":
        return ("The earlier snapshot is passing.spg.json. Commit edits only through the project's Mizume MCP "
                "tools. You can also read the structural diff with python3 history.py or look up node IDs with "
                "python3 history.py reference ID... or python3 history.py current ID....")
    build = ("cargo build --offline --locked --release && python3 check.py target/release/libxxhash_api.dylib"
             if arm=="rust" else "clang++ -x c++ -std=c++17 -O2 -dynamiclib xxhash.c unseeded.cpp "
             "-o libxxhash.dylib && python3 check.py ./libxxhash.dylib")
    return (f"Git HEAD is the earlier passing reference. You may use Git diff and partial restoration, editors, "
            f"batch tools, the compiler and tests. Run {build}. The language server is "
            f"{args.rust_analyzer if arm=='rust' else args.clangd}. python3 lsp_query.py --help describes its client.")


def files(project, original=None):
    # Preserve original source, fixtures and licenses. Include newly authored compilation units.
    # Paths containing machine-specific configuration and build output are not portable sources.
    result = {}
    for root, dirs, names in os.walk(project):
        dirs[:] = [d for d in dirs if d not in {".git","target",".cache","__pycache__"}
                   and not (Path(root)/d).is_symlink()]
        for name in names:
            path = Path(root)/name
            rel = path.relative_to(project).as_posix()
            if name in {".mizume.lock","compile_commands.json","lsp_query.py"}:
                continue
            if original is not None and rel not in original and path.suffix not in SOURCE_TYPES:
                continue
            if not path.is_file() or path.is_symlink():
                raise ValueError("unsupported_source_file")
            result[rel] = path.read_bytes()
    return result


def observations(events, preview=False):
    edits, mentions = [], Counter()
    failed_commands = 0
    offered, requested, matched = [], 0, 0
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = event.get("item",{})
        if event.get("type")!="item.completed":
            continue
        if item.get("type")=="command_execution":
            failed_commands += int(item.get("exit_code") not in (None,0))
            for name in ("git diff","git restore","git show","check.py","history.py"):
                if name in item.get("command",""):
                    mentions[name] += 1
        if (item.get("type")!="mcp_tool_call"
                or item.get("server") != MCP_SERVER or item.get("tool") not in ("apply","verify")):
            continue
        tool = item["tool"]
        if tool=="verify" and isinstance(item.get("arguments"),dict) and isinstance(item["arguments"].get("reference"),str):
            requested += 1
        result = item.get("result") or {}
        if item.get("status")!="completed" or result.get("isError") or not isinstance(item.get("arguments"),dict):
            continue
        for part in result.get("content",[]):
            if part.get("type")=="text":
                try:
                    payload = json.loads(part["text"])
                except (KeyError,json.JSONDecodeError):
                    continue
                if isinstance(payload,dict) and type(payload.get("revision")) is int and "diagnostics" not in payload:
                    if tool=="apply":
                        edits.append(item["arguments"])
                        matched += int(item["arguments"] in offered)
                    elif "snapshot_repair" in payload:
                        suggestion = payload.get("suggested_call",{})
                        if suggestion.get("tool")=="apply" and isinstance(suggestion.get("arguments"),dict):
                            offered.append(suggestion["arguments"])
                    break
    metrics = {"command_mentions":dict(mentions),"nonzero_shell_exits":failed_commands}
    if preview:
        metrics.update(reference_queries=requested, historical_offers=len(offered), matched_historical_applies=matched)
    return edits, metrics


def prove_mcp(before, after, edits, binary, root):
    if not edits:
        raise ValueError("no_successful_structural_edit")
    write_sources(root,before)
    graph = root/"solution.spg.json"
    processes = []
    for arguments in edits:
        try:
            body, metrics = host_call(binary,graph,"mcp","apply",arguments)
        except ValueError as exc:
            raise ValueError("structural_edit_replay_failed") from exc
        processes.append({"revision":body["revision"], **metrics})
    if files(root,before)!=after:
        raise ValueError("structural_edit_replay_mismatch")
    return processes


def grade(arm, project, binary, client, before):
    approved = json.loads(before["solution.spg.json"]) if arm=="mizume" else None
    if arm=="mizume" and (project/"passing.spg.json").read_bytes()!=before["passing.spg.json"]:
        raise ValueError("reference_changed")
    return grade_copy(arm,project,binary,client,approved)


def run_trial(args, condition, repetition, client, archives, sessions, calibration):
    arm = arm_for(condition)
    binary = getattr(args,binary_key(condition))
    args.binary = binary
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        project = root/"project"
        prepare_handoff(arm,project,binary,args.xxhash,args.crate,keep_reference_library=not args.preview or condition=="with_build")
        before = files(project)
        initial = archive(archives,before)
        if initial != calibration[condition]["input_sha256"]:
            raise ValueError("starting sources differ from calibration")
        if arm!="mizume":
            shutil.copyfile(ROOT/"benchmarks/agents/lsp_query.py",project/"lsp_query.py")
        prompt = PROMPT+"\n\n"+delivery(arm,args)+" Work inside this trial workspace."
        result = agent_run(args,arm,project,prompt,allow_build=args.preview)
        row = codex_metrics(result,args.token_budget,observe_commands=True)
        edits, row["recovery_observations"] = observations(result[1],args.preview)
        for step in row["mizume_trace"]:
            error = step.pop("tool_error","")
            if args.preview and step["tool"]=="build" and (step["status"]!="completed" or step["diagnostics"] or error):
                step["failure_class"] = ("approval_required" if "requires approval" in error.lower() else
                                         "tool_diagnostic" if step["diagnostics"] else "unknown")
        session = row.get("session_sha256")
        if session and session in sessions:
            raise ValueError("reused agent session")
        if session:
            sessions.add(session)
        row.update(condition=condition,repetition=repetition,input_sha256=initial,
                   peak_context_tokens=None,passed=False)
        start = time.monotonic()
        try:
            after = files(project,before)
            row["output_sha256"] = archive(archives,after)
            if arm=="mizume":
                row["edits_sha256"] = archive(archives,{"edits.json":json.dumps(edits,sort_keys=True).encode()})
                row["successful_apply_ops"] = [[e.get("op") for e in a["edits"]] for a in edits]
                row["kernel_replay"] = prove_mcp(before,after,edits,binary,root/"replay")
                row["structural_edits_replayed"] = True
            # Rebuild from precisely the source bytes that the report names.
            submitted = root/"submitted"
            restore(archives,row["output_sha256"],submitted)
            row["checks"] = grade(arm,submitted,binary,client,before)
            expected = calibration[condition]["observations"]["restored"]
            if any(row["checks"][k]!=expected[k] for k in ("ordinary","word_probe")):
                raise ValueError("unexpected_public_values")
            row["passed"] = bool(session and row["failure"] is None and row["within_token_budget"])
        except (ValueError, OSError, subprocess.SubprocessError, KeyError) as exc:
            # Arbitrary compiler diagnostics can include paths or source text.
            row["grading_failure"] = safe_error(exc)
        row["grading_seconds"] = time.monotonic()-start
        return row


def safe_error(exc):
    message = str(exc)
    known = ("public_abi_mismatch","unexpected_public_values","saved_example_failed","changed_requirement_or_c_export","reference_changed","word_read_unavailable",
             "ordinary_consumer_failed","word_probe_consumer_failed","no_successful_structural_edit",
             "structural_edit_replay_failed","structural_edit_replay_mismatch","the supplied examples changed",
             "saved results differ from the expected recovery stage")
    return message if message in known else type(exc).__name__


def bypass_words(arm, good):
    changed = good.copy()
    if arm=="mizume":
        prior = json.loads(good["passing.spg.json"])["nodes"]
        graph = json.loads(good["solution.spg.json"])
        words, = [n for n in prior.values() if n.get("name")=="little_endian_word"]
        node = str(words["result"])
        graph["nodes"][node] = prior[node]
        for missing in prior.keys()-graph["nodes"].keys():
            graph["nodes"][missing] = prior[missing]
        changed["solution.spg.json"] = json.dumps(graph).encode()
    elif arm=="rust":
        path = CRATE+"/src/xxh32.rs"
        # Leave the optimized primitive available while routing actual loads around it.
        text = good[path].decode().replace("get_unaligned_chunk::<u32>(", "individual_bytes(")
        text += "\nfn individual_bytes(b: &[u8], i: usize) -> u32 { u32::from_ne_bytes([b[i],b[i+1],b[i+2],b[i+3]]) }\n"
        changed[path] = text.encode()
    else:
        old = b"#define XXH_get32bits(p) XXH_readLE32_align(p, align)"
        changed["xxhash.h"] = good["xxhash.h"].replace(old,
            b"#define XXH_get32bits(p) ((xxh_u32)(p)[0] | ((xxh_u32)(p)[1]<<8) | ((xxh_u32)(p)[2]<<16) | ((xxh_u32)(p)[3]<<24))")
    return changed


def grade_fixture(args, condition, client, root):
    arm = arm_for(condition)
    binary = getattr(args,binary_key(condition))
    project = root/"project"
    prepare_handoff(arm,project,binary,args.xxhash,args.crate,keep_reference_library=not args.preview or condition=="with_build")
    initial = files(project)
    good = initial.copy()
    if arm=="mizume":
        graph = project/"solution.spg.json"
        state = json.loads(graph.read_bytes())
        prior = json.loads(initial["passing.spg.json"])
        node, = [int(i) for i,n in state["nodes"].items() if n=={"kind":"i32","value":14}
                 and prior["nodes"].get(i)=={"kind":"i32","value":13}]
        args_edit = {"revision":state["revision"], "edits":[{"op":"replace","id":node,"node":prior["nodes"][str(node)]}]}
        reply,_ = call(binary,graph,"apply",args_edit)
        if reply["isError"]:
            raise ValueError("unusable reference repair")
        good["solution.spg.json"] = graph.read_bytes()
        prove_mcp(initial,good,[args_edit],binary,root/"replay")
        whole = {**good,"solution.spg.json":initial["passing.spg.json"]}
        weakened = json.loads(good["solution.spg.json"])
        last = max(int(i) for i,n in weakened["nodes"].items() if n["kind"]=="requirement")
        del weakened["nodes"][str(last)]
        missing = {**good,"solution.spg.json":json.dumps(weakened).encode()}
    else:
        source = "xxhash.h" if arm=="cpp" else CRATE+"/src/xxh32_common.rs"
        if output("git","rev-list","--all","--count",cwd=project)!="1":
            raise ValueError("unexpected reference history")
        output("git","restore","--source=HEAD","--",source,cwd=project)
        good[source] = (project/source).read_bytes()
        whole = good.copy()
        if arm=="rust":
            whole["src/lib.rs"] = subprocess.check_output(["git","show","HEAD:src/lib.rs"],cwd=project)
        else:
            del whole["unseeded.cpp"]
        missing = {**good,"examples.json":json.dumps(json.loads(good["examples.json"])[:-1]).encode()}
    narrow = good.copy()
    if arm=="mizume":
        graph = json.loads(good["solution.spg.json"])
        export, = [n for n in graph["nodes"].values() if n.get("symbol")=="XXH32_unseeded"]
        export["signature"]["returns"] = "i32"
        narrow["solution.spg.json"] = json.dumps(graph).encode()
    elif arm=="rust":
        name = "src/lib.rs"
        narrow[name] = good[name].replace(b"XXH32_unseeded(data: *const u8, len: usize)",
                                          b"XXH32_unseeded(data: *const u8, len: u32)").replace(
                                          b"XXH32(data, len, 0)",b"XXH32(data, len as usize, 0)")
    else:
        narrow["unseeded.cpp"] = good["unseeded.cpp"].replace(b"size_t size",b"unsigned int size")
    states = {}
    for label, content in (("fault",initial),("whole_reference",whole),("removed_example",missing),
                           ("bypassed_word_read",bypass_words(arm,good)),("wrong_abi",narrow),("restored",good)):
        candidate = root/label
        write_sources(candidate,content)
        try:
            checks = grade(arm,candidate,binary,client,initial)
        except ValueError as exc:
            if label=="restored":
                raise
            outcome = safe_error(exc)
            expected = ({"fault":"saved_example_failed","whole_reference":"changed_requirement_or_c_export",
                         "removed_example":"changed_requirement_or_c_export","bypassed_word_read":"word_read_unavailable",
                         "wrong_abi":"changed_requirement_or_c_export"} if arm=="mizume" else
                        {"fault":"saved results differ from the expected recovery stage",
                         "whole_reference":"saved results differ from the expected recovery stage",
                         "removed_example":"the supplied examples changed","bypassed_word_read":"word_probe_consumer_failed",
                         "wrong_abi":"public_abi_mismatch"})
            if outcome != expected[label]:
                raise ValueError(f"unexpected {arm}/{label} rejection: {outcome}") from exc
            states[label] = outcome
        else:
            if label!="restored":
                raise ValueError("negative calibration accepted: "+label)
            states[label] = checks
    return {"input_sha256":digest(initial),"restored_sha256":digest(good),"observations":states}


def order(preview=False):
    rng = random.Random(0)
    for repeat in range(1,6):
        shuffled = list(conditions(preview))
        rng.shuffle(shuffled)
        for condition in shuffled:
            yield repeat, condition


def calibration_data(preview=False):
    path = ROOT/"docs/measurements/xxhash/xxhash-handoff-calibration.jsonl"
    header, *rows = map(json.loads,path.read_bytes().splitlines())
    if (header["config"]["binaries"]!=BINARIES or [r["condition"] for r in rows]!=list(CONDITIONS)
            or rows[0]["input_sha256"]!=rows[1]["input_sha256"]):
        raise ValueError("unexpected published calibration")
    by_condition = {r["condition"]:r for r in rows}
    if preview:
        by_condition["with_build"] = by_condition["before"]
        clean = ROOT/"docs/measurements/xxhash/xxhash-clean-starts.jsonl"
        starts = list(map(json.loads,clean.read_bytes().splitlines()))
        if [r["condition"] for r in starts]!=list(CONDITIONS):
            raise ValueError("incorrect clean cohort")
        for r in starts:
            key = r["condition"]
            if by_condition[key]["input_sha256"]!=r["previous_sha256"]:
                raise ValueError("unexpected calibration predecessor")
            by_condition[key] = {**by_condition[key],"input_sha256":r["clean_sha256"]}
    return by_condition


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    parser.add_argument("--before",type=Path,required=True)
    parser.add_argument("--after",type=Path,required=True)
    parser.add_argument("--xxhash",type=Path,required=True)
    parser.add_argument("--crate",type=Path,required=True)
    parser.add_argument("--preflight",action="store_true")
    parser.add_argument("--preview",action="store_true",help="run the five-condition historical verification study")
    parser.add_argument("--rust-analyzer",required=True)
    parser.add_argument("--clangd",default="clangd")
    parser.add_argument("--codex",default="codex")
    args = parser.parse_args()
    for key in ("before","after","xxhash","crate"):
        setattr(args,key,getattr(args,key).resolve())
    binaries = PREVIEW_BINARIES if args.preview else BINARIES
    if any(sha(getattr(args,k))!=v for k,v in binaries.items()) or sha(args.crate)!=CRATE_SHA:
        parser.error("unexpected registered binary or crate")
    args.seconds, args.token_budget, args.model = 180,350_000,COMPARISON_MODEL
    args.binary = args.after
    servers = {k:version([getattr(args,k),"--version"]) for k in ("rust_analyzer","clangd")}
    if not all(servers.values()):
        parser.error("both language servers must be executable")
    with tempfile.TemporaryDirectory() as tmp, args.output.open("x") as stream:
        root = Path(tmp).resolve()
        client = upstream_client(args.xxhash,root)
        config = {"binaries":binaries,"upstream":UPSTREAM,"rust_crate_sha256":CRATE_SHA,"client_sha256":sha(client),
                  "model":args.model,"seconds_limit":args.seconds,"token_limit":args.token_budget,
                  "repetitions":5,"seed":0,"preflight":args.preflight,"environment":{**provenance(args),**servers}}
        if args.preview:
            config.update(study="historical_preview",allow_mcp_build=True)
        print(json.dumps({"config":config}),file=stream,flush=True)
        if args.preflight:
            for condition in conditions(args.preview):
                directory = root/condition
                directory.mkdir()
                row = grade_fixture(args,condition,client,directory)
                print(json.dumps({"condition":condition,**row}),file=stream,flush=True)
            return
        archives = source_directory(args.output)
        archives.mkdir()
        calibration = calibration_data(args.preview)
        sessions = set()
        for repeat, condition in order(args.preview):
            print(f"XXH32 {repeat} {condition}",flush=True)
            row = run_trial(args,condition,repeat,client,archives,sessions,calibration)
            print(json.dumps(row),file=stream,flush=True)


if __name__ == "__main__":
    main()
