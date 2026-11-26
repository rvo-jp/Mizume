"""Find an executed regression among changes in disjoint paths of an XXH32 wrapper."""
from argparse import ArgumentParser
from base64 import b64decode
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.branch_merge_trials import PROJECT, commit, fixture_example
from benchmarks.recovery.derived_example_repair import apply, gate_image, grade
from benchmarks.recovery.history_patch_controls import candidates, history, initialize
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.xxhash.integrated_maintenance import build_library
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_replay import restore, write_sources
from benchmarks.native.native_example_batch_trials import workload
from benchmarks.xxhash.xxhash_contracts import fixture_bytes, reference_data
from benchmarks.xxhash.xxhash_migration import wrap
from benchmarks.xxhash.xxhash_trials import files

SYMBOL = "XXH32_guarded_profile"
LATE = 23
PROBE = '''
import ctypes, pathlib, sys
data = pathlib.Path(sys.argv[2]).read_bytes()
symbol = getattr(ctypes.CDLL(sys.argv[1]), sys.argv[3])
symbol.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32)
symbol.restype = ctypes.c_int32
print(symbol(data, len(data), 0))
'''


def profile_wrapper(e, delegate, symbol):
    name = symbol.removeprefix("XXH32_")
    data = e.node("parameter",name="data",ty="byte_view")
    seed = e.node("parameter",name="seed",ty="i32")
    active = e.integer(0)
    inactive = [e.integer(0) for _ in range(LATE)]
    offset = e.node("let",name="offset",ty="i32",value=e.integer(0))
    condition = e.binary("equal",e.read(seed),e.integer(0))
    late,*others = inactive
    for value in others:
        late = e.binary("add",late,value)
    early = e.node("set",binding=offset,value=active)
    after = e.node("set",binding=offset,value=late)
    select = e.node("if",condition=condition,then_block=e.node("block",statements=[early]),
                    else_block=e.node("block",statements=[after]))
    hash_ = e.node("call",function=delegate["function"],args=[e.read(data),e.read(seed)])
    root = e.node("function",name=name,params=[data,seed],returns="i32",
                  body=e.node("block",statements=[offset,select]),result=e.binary("add",hash_,e.read(offset)))
    e.node("module",name=name,functions=[root],exports=[root])
    e.node("c_export",symbol=symbol,function=root,signature=delegate["signature"])
    return root,active,inactive


def seed_program(binary, work, base, oracle, symbols, in_transaction=False):
    path, _ = workload(work,binary,480)
    state = json.loads(path.read_bytes())
    delegate, = [node for node in state["nodes"].values() if node.get("symbol")=="XXH32"]
    e = GraphEdits(state["revision"],state["next_id"])
    wrappers = [profile_wrapper(e,delegate,symbol) for symbol in symbols]
    source, wanted = fixture_example(path,0)
    checks = [dict(op="derive_example",from_requirement=source,function=root,
                   inputs=[dict(from_input=0),0],expected_result=wanted,retained=True,
                   statement="Seed zero keeps the published return value") for root,_,_ in wrappers]
    original = apply(binary,path,[*e.requests[1:],*checks],verify=True)
    requirements = [row["id"] for row in original["inserted"][-len(symbols):]]
    confirmed = json.loads(path.read_bytes())
    fixtures = confirmed["byte_fixtures"]
    ref, = fixtures["requirements"][str(requirements[0])]
    if any(fixtures["requirements"][str(id)] != [ref] for id in requirements):
        raise ValueError("the historic checks should share the same fixture")
    payload = b64decode(fixtures["content"][ref["sha256"]],validate=True)
    length, start, _ = next(key for key in oracle if key[0]==len(payload) and key[2]==0
                            and bytes(fixture_bytes(key[0],key[1]))==payload)
    if wanted!=oracle[length,start,0]:
        raise ValueError("recorded seed-zero value disagrees with the oracle")
    newer = [dict(check,from_requirement=id,inputs=[dict(from_input=0),1],
                  expected_result=wrap(oracle[length,start,1]+LATE),
                  statement="Nonzero seeds use the later release's adjustment")
             for id,check in zip(requirements,checks,strict=True)]
    changes = [dict(op="replace",id=id,node=dict(kind="i32",value=1))
               for _,active,inactive in wrappers for id in (active,*inactive)] + newer
    if in_transaction:
        starting = path.read_bytes()
        request = dict(revision=confirmed["revision"],verify=True,edits=changes)
        reply, rejected = call(base,path,"apply",request)
        if (not reply["isError"] or rejected["diagnostics"][0]["code"]!="function_example_failed"
                or path.read_bytes()!=starting):
            raise ValueError(rejected)
        comparison = work/"unverified.spg.json"
        comparison.write_bytes(starting)
        unverified = apply(binary,comparison,changes)
        saved = comparison.read_bytes()
        revision = unverified["revision"]
        start_time = monotonic()
        reply, receipt = call(binary,path,"apply",dict(request,repair_from_base=True))
        seconds = monotonic()-start_time
        anchor_valid = receipt.get("snapshot_repair",{}).get("reference_revision")==confirmed["revision"]
    else:
        git(work,"init","-b","main","--quiet")
        parent = commit(work,"Published profile with no later adjustment",PROJECT)
        faulty = apply(binary,path,changes)
        commit(work,"New adjustment and seed-zero regression",PROJECT)
        saved = path.read_bytes()
        reply, rejected = call(base,path,"recover",{})
        if (not reply["isError"] or rejected["diagnostics"][0]["code"]!="repair_search_limit"
                or path.read_bytes()!=saved):
            raise ValueError(rejected)
        revision = faulty["revision"]+1
        start_time = monotonic()
        reply, receipt = call(binary,path,"recover",{})
        seconds = monotonic()-start_time
        anchor_valid = receipt.get("reference_commit")==parent
    if reply["isError"]:
        raise ValueError(receipt)
    repair = receipt["snapshot_repair"]
    after = json.loads(path.read_bytes())
    before = json.loads(saved)
    changed = [int(id) for id,node in before["nodes"].items() if after["nodes"].get(id)!=node]
    selected = [active for _,active,_ in wrappers]
    applied = [repair["node"]] if len(symbols)==1 else repair["nodes"]
    if (not anchor_valid or applied!=selected or changed!=selected
            or repair["coverage"]!={"cases":len(symbols),"excluded":LATE*len(symbols)}
            or repair["native_trials"]!=len(symbols)
            or len(receipt["verified_requirements"])!=len(original["verified_requirements"])+len(symbols)
            or receipt["revision"]!=revision):
        raise ValueError(receipt)
    profile = {key:wrap(value+(LATE if key[2] else 0)) for key,value in oracle.items()}
    image = build_library("mizume",work,work/"native",binary)
    record = dict(before_candidates=(LATE+1)*len(symbols),seconds=round(seconds,6),
                  baseline_diagnostic=rejected["diagnostics"][0],repair=repair,
                  mode="verified_edit" if in_transaction else "git_recovery",
                  verified=len(receipt["verified_requirements"]),external=grade(image,oracle,symbols,profile))
    return record,payload,[wanted,profile[length,start,1]],profile


def definition(arm, symbol=SYMBOL):
    names = [f"adjust_{i}" for i in range(LATE)]
    term = "+".join(names)
    if arm=="rust":
        variables = "\n\n".join(f"        let {name}:u32 = 0;" for name in names)
        return f'''\n#[no_mangle]
pub unsafe extern "C" fn {symbol}(data:*const u8, len:usize, seed:u32)->u32 {{
    let base = unsafe {{ XXH32(data.cast(), len, seed) }};
    let offset = if seed == 0 {{
        let initial:u32 = 0;
        initial
    }} else {{
{variables}
        {term}
    }};
    base.wrapping_add(offset)
}}
'''.encode()
    variables = "\n\n".join(f"        const unsigned {name} = 0;" for name in names)
    return f'''\nextern "C" XXH32_hash_t {symbol}(const void *data, size_t len, unsigned seed) {{
    if (seed == 0) {{
        const unsigned initial = 0;
        return XXH32(data, len, seed) + initial;
    }} else {{
{variables}
        return XXH32(data, len, seed) + ({term});
    }}
}}
'''.encode()


def parse_coverage(stdout):
    counts = {}
    for line in stdout.splitlines():
        match = re.match(r"^\s*(\d+)\|\s*(\d*)\|", line)
        if match:
            counts[int(match[1])] = int(match[2]) if match[2] else None
    return counts


def source_coverage(arm, work, project, source, data, samples):
    start = monotonic()
    if arm == "rust":
        command = ["cargo","rustc","--locked","--offline","--release","--target-dir",work/"cov-rust",
                   "--lib","--","-C","instrument-coverage"]
        library = work/"cov-rust/release/libxxhash_api.dylib"
    else:
        library = work/"cov-cpp.dylib"
        command = ["clang++","-x","c++","-std=c++17","-O2","-dynamiclib","-fprofile-instr-generate",
                   "-fcoverage-mapping",project/"xxhash.c",source,"-o",library]
    try:
        subprocess.run(command,cwd=project,check=True,capture_output=True,timeout=30)
        input_file = work/"fixture.bin"
        input_file.write_bytes(data)
        masks = []
        for index,(symbol,fault_value) in enumerate(samples):
            raw = work/f"source-cov-{index}.profraw"
            sample = subprocess.check_output([sys.executable,"-c",PROBE,library,input_file,symbol],text=True,timeout=15,
                                             env=dict(os.environ,LLVM_PROFILE_FILE=str(raw)))
            if int(sample)!=fault_value:
                raise ValueError("compiler coverage changed the failing result")
            profile = work/f"source-cov-{index}.profdata"
            subprocess.run(["xcrun","llvm-profdata","merge","-sparse",raw,"-o",profile],check=True,
                           capture_output=True,timeout=15)
            coverage = source_lines(project,source,library,profile)
            if not coverage:
                return None,dict(error="No unambiguous source line coverage",stage="llvm-cov")
            masks.append(coverage)
    except subprocess.CalledProcessError as error:
        stderr = error.stderr.decode(errors="replace") if isinstance(error.stderr,bytes) else error.stderr
        details = (stderr or str(error)).strip().splitlines()
        return None,dict(error=details[-1],stage=Path(error.cmd[0]).name)
    return masks,dict(seconds_to_trace=round(monotonic()-start,6))


def source_lines(project, source, library, profile):
    exported = subprocess.check_output(["xcrun","llvm-cov","export",library,f"-instr-profile={profile}"],
                                       cwd=project,text=True,stderr=subprocess.PIPE,timeout=15)
    names = {file["filename"] for section in json.loads(exported)["data"] for file in section["files"]
             if (project/file["filename"]).resolve()==source.resolve()}
    if len(names)!=1:
        return None
    name, = names
    report = subprocess.check_output(["xcrun","llvm-cov","show",library,f"-instr-profile={profile}",name],
                                     cwd=project,stderr=subprocess.PIPE,text=True,timeout=15)
    return parse_coverage(report)


def covered_patches(patches, mask):
    result = []
    for _,header,patch in patches:
        # This workload uses one changed declaration per hunk.
        line = int(re.search(r"\+(\d+)", header)[1])
        if mask.get(line) not in (0,1):
            return None
        if mask[line]:
            result.append(patch)
    return result


def control(arm, work, binary, data, expected, oracle, profile, use_coverage):
    work.mkdir()
    _,_,accepted = history(arm,work)
    base = work/"accepted"
    restore(ROOT/f"docs/measurements/integrated-maintenance-{arm}.sources",accepted,base)
    content = files(base)
    name = "src/lib.rs" if arm=="rust" else "unseeded.cpp"
    wrapper = definition(arm)
    older = dict(content,**{name:content[name]+wrapper})
    fault = dict(content,**{name:content[name]+wrapper.replace(b" = 0;",b" = 1;")})
    project = work/"git"
    project.mkdir()
    head = initialize(project,older,fault)
    patches = list(candidates(project,head))
    if len(patches)!=LATE+1:
        raise ValueError("expected every changed declaration to be visible in the Git diff")
    before,_ = gate_image(arm,work,"fault",binary,fault,(),data,(SYMBOL,))
    if before!=[[wrap(expected[0]+1),expected[1]]]:
        raise ValueError(before)
    start = monotonic()
    passing = []
    for i,(_,_,patch) in enumerate(patches):
        observed,image = gate_image(arm,work,i,binary,fault,(patch,),data,(SYMBOL,))
        if observed==[expected]:
            passing.append((i,image))
    seconds = monotonic()-start
    (_,image), = passing
    result = dict(native_trials=len(patches),seconds=round(seconds,6),external=grade(image,oracle,(SYMBOL,),profile))
    if use_coverage:
        masks, details = source_coverage(arm,work,project,project/name,data,[(SYMBOL,wrap(expected[0]+1))])
        if masks:
            survivors = covered_patches(patches,masks[0])
            if survivors is None:
                details.update(error="The coverage mask does not classify every changed declaration")
            else:
                started = monotonic()
                observed, image = gate_image(arm,work,"coverage-guided",binary,fault,survivors,data,(SYMBOL,))
                if len(survivors)!=1 or observed!=[expected]:
                    raise ValueError((len(survivors),observed))
                details.update(native_trials=len(survivors),seconds_to_verify=round(monotonic()-started,6),
                               external=grade(image,oracle,(SYMBOL,),profile))
        result["compiler_coverage"] = details
    return result


def transaction_control(arm, work, binary, data, expected, oracle, profile, symbols):
    work.mkdir()
    _,_,accepted = history(arm,work)
    source = work/"accepted"
    restore(ROOT/f"docs/measurements/integrated-maintenance-{arm}.sources",accepted,source)
    content = files(source)
    name = "src/lib.rs" if arm=="rust" else "unseeded.cpp"
    definitions = b"\n".join(definition(arm,symbol) for symbol in symbols)
    old = dict(content,**{name:content[name]+definitions})
    edited = dict(content,**{name:content[name]+definitions.replace(b" = 0;",b" = 1;")})
    project = work/"worktree"
    project.mkdir()
    write_sources(project,old)
    git(project,"init","--quiet")
    git(project,"add","--force","--",*sorted(old))
    git(project,"commit","--quiet","-m","Passing application before the change")
    original = git(project,"rev-parse","HEAD")
    write_sources(project,edited)
    start = monotonic()
    patches = list(candidates(project))
    count = (LATE+1)*len(symbols)
    if len(patches)!=count:
        raise ValueError(f"found {len(patches)} hunks instead of {count}")
    samples = [(symbol,wrap(expected[0]+1)) for symbol in symbols]
    masks,trace = source_coverage(arm,work,project,project/name,data,samples)
    if masks is None:
        raise ValueError(trace)
    rows = [covered_patches(patches,mask) for mask in masks]
    if any(row is None or len(row)!=1 for row in rows):
        raise ValueError("the code coverage did not isolate one expression in each failed scope")
    selected = [row[0] for row in rows]
    if len(set(selected))!=len(symbols):
        raise ValueError("the source evidence did not distinguish the failures")
    observed,image = gate_image(arm,work,"verified",binary,edited,selected,data,symbols)
    if observed!=[expected]*len(symbols):
        raise ValueError(observed)
    external = grade(image,oracle,symbols,profile)
    repaired_file = work/"candidate-verified"/name
    (project/name).write_bytes(repaired_file.read_bytes())
    remaining = list(candidates(project))
    if len(remaining)!=LATE*len(symbols) or git(project,"rev-parse","HEAD")!=original:
        raise ValueError("the repair must keep the independent declarations and leave Git history intact")
    return dict(candidates=count,selected=len(selected),remaining_changes=len(remaining),
                seconds=round(monotonic()-start,6),external=external,
                trace=trace,source_publication="verified worktree",failed_version_git_commits=0)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--baseline",type=Path,required=True,help="Binary at c8d76c6")
    parser.add_argument("--multiple",action="store_true",help="Exercise two independent guarded profiles against 17d62bf.")
    parser.add_argument("--in-transaction",action="store_true",help="Repair while verifying the edits against the committed SPG.")
    parser.add_argument("--controls",action="store_true")
    parser.add_argument("--coverage-controls",action="store_true",help="Try source coverage on both compiled controls.")
    args = parser.parse_args()
    if args.multiple and not args.in_transaction and (args.controls or args.coverage_controls):
        parser.error("use --in-transaction when comparing two profiles against source control")
    symbols = (SYMBOL, "XXH32_guarded_second") if args.multiple else (SYMBOL,)
    binary,baseline = args.binary.resolve(),args.baseline.resolve()
    oracle,_ = reference_data()
    with TemporaryDirectory() as folder:
        work = Path(folder)
        result,data,expected,profile = seed_program(binary,work/"mizume",baseline,oracle,symbols,args.in_transaction)
        record = {"binary_sha256":sha256(binary.read_bytes()).hexdigest(),
                  "baseline_sha256":sha256(baseline.read_bytes()).hexdigest(),"mizume":result}
        if args.controls or args.coverage_controls:
            if args.in_transaction:
                record["controls"] = {arm:transaction_control(arm,work/arm,binary,data,expected,oracle,profile,symbols)
                                      for arm in ("rust","cpp")}
            else:
                record["controls"] = {arm:control(arm,work/arm,binary,data,expected,oracle,profile,args.coverage_controls)
                                      for arm in ("rust","cpp")}
        print(json.dumps(record,indent=2))


if __name__=="__main__":
    main()
