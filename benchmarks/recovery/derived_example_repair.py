"""Ask one new question about two XXH32 repairs using a saved buffer and a changed seed."""
from argparse import ArgumentParser
from base64 import b64decode
from collections import Counter
import ctypes
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.support import GraphEdits, ROOT, call
from benchmarks.migration.branch_merge_trials import PROJECT, commit, fixture_example
from benchmarks.recovery.history_patch_controls import candidates, history, initialize
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.compatibility.xxhash.integrated_maintenance import build_library
from benchmarks.migration.migration_replay import restore, write_sources
from benchmarks.native.native_example_batch_trials import workload
from benchmarks.compatibility.xxhash.xxhash_contracts import fixture_bytes, reference_data
from benchmarks.compatibility.xxhash.xxhash_examples import check, oracle_examples
from benchmarks.compatibility.xxhash.xxhash_migration import wrap
from benchmarks.compatibility.xxhash.xxhash_trials import files

SYMBOL = "XXH32_profile_seed"
BATCH_SYMBOLS = (SYMBOL, "XXH32_profile_alternate")


def apply(binary, path, edits, *, verify=False):
    revision = json.loads(path.read_bytes())["revision"]
    response, result = call(binary,path,"apply",dict(revision=revision,verify=verify,edits=edits))
    if response["isError"]:
        raise ValueError(result)
    return result


def wrapper(e, delegate, symbol):
    name = symbol.removeprefix("XXH32_")
    data = e.node("parameter",name="data",ty="byte_view")
    seed = e.node("parameter",name="seed",ty="i32")
    left,right = e.integer(0),e.integer(0)
    a = e.node("let",name="a",ty="i32",value=left)
    b = e.node("let",name="b",ty="i32",value=right)
    offset = e.node("let",name="offset",ty="i32",value=e.binary("multiply",e.read(a),e.read(b)))
    is_one = e.binary("equal",e.read(seed),e.integer(1))
    override = e.node("set",binding=offset,value=e.read(a))
    choose = e.node("if",condition=is_one,then_block=e.node("block",statements=[override]),
                    else_block=e.node("block",statements=[]))
    base = e.node("call",function=delegate["function"],args=[e.read(data),e.read(seed)])
    function = e.node("function",name=name,params=[data,seed],returns="i32",
                      body=e.node("block",statements=[a,b,offset,choose]),
                      result=e.binary("add",base,e.read(offset)))
    e.node("module",name=name,functions=[function],exports=[function])
    e.node("c_export",symbol=symbol,function=function,signature=delegate["signature"])
    return function,(left,right)


def prepare(binary, directory, symbols=(SYMBOL,)):
    path, _ = workload(directory,binary,480)
    state = json.loads(path.read_bytes())
    delegate, = [n for n in state["nodes"].values() if n.get("symbol")=="XXH32"]
    e = GraphEdits(state["revision"],state["next_id"])
    wrappers = [wrapper(e,delegate,symbol) for symbol in symbols]
    source,expected = fixture_example(path,0)
    cases = [dict(op="derive_example",from_requirement=source,function=function,
                  inputs=[dict(from_input=0),0],expected_result=expected,
                  statement="The disabled profile keeps the original hash at seed zero",retained=True)
             for function,_ in wrappers]
    added = apply(binary,path,[*e.requests[1:],*cases],verify=True)
    originals = [entry["id"] for entry in added["inserted"][-len(symbols):]]
    groups = [(example,toggles) for example,(_,toggles) in zip(originals,wrappers,strict=True)]
    return path,groups,len(added["verified_requirements"])


def grade(image, oracle, symbols, profile_oracle=None):
    rows = check(image,oracle_examples(oracle,fixture_bytes,{"XXH32_record":1,"XXH32_unseeded":0}))
    library = ctypes.CDLL(str(image.resolve()))
    payloads = {}
    for symbol in symbols:
        profile = abi_function(library, symbol)
        for (length,offset,seed),expected in (oracle if profile_oracle is None else profile_oracle).items():
            key = (length,offset)
            if key not in payloads:
                payloads[key] = bytes(fixture_bytes(length,offset))
            rows.append(dict(symbol=symbol,passed=wrap(profile(payloads[key],length,seed))==expected))
    if not all(row["passed"] for row in rows):
        raise ValueError(Counter(row["symbol"] for row in rows if not row["passed"]))
    return dict(Counter(row["symbol"] for row in rows))


def json_bytes(value):
    return len(json.dumps(value, separators=(",", ":")).encode())


def abi_function(library, symbol):
    function = getattr(library, symbol)
    function.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32)
    function.restype = ctypes.c_uint32
    return function


def source_wrapper(arm, symbol):
    if arm == "rust":
        return f'''
#[no_mangle]
pub unsafe extern "C" fn {symbol}(data: *const u8, len: usize, seed: u32) -> u32 {{
    let a: u32 = 0;

    let b: u32 = 0;
    let base = unsafe {{ XXH32(data.cast(), len, seed) }};
    base.wrapping_add(if seed == 1 {{ a }} else {{ a * b }})
}}
'''
    return f'''
extern "C" XXH32_hash_t {symbol}(const void *data, size_t len, unsigned seed) {{
    const unsigned a = 0;

    const unsigned b = 0;
    return XXH32(data, len, seed) + (seed == 1 ? a : a * b);
}}
'''


def gate_image(arm, work, label, binary, faulty, patches, data, symbols):
    draft = work/f"candidate-{label}"
    write_sources(draft, faulty)
    for patch in patches:
        subprocess.run(["git", "apply", "--reverse", "--unidiff-zero", "--whitespace=nowarn", "-"],
                       input=patch, cwd=draft, check=True, capture_output=True, timeout=10)
    image = build_library(arm, draft, work/f"native-{label}", binary)
    lib = ctypes.CDLL(str(image))
    rows = [[wrap(fn(data, len(data), seed)) for seed in (0, 1)]
            for fn in (abi_function(lib, symbol) for symbol in symbols)]
    return rows, image


def control(arm, work, binary, symbols, data, expected, oracle, preserve_reference):
    work.mkdir()
    _, _, clean = history(arm, work)
    accepted = work/"accepted"
    restore(ROOT/f"docs/measurements/integrated-maintenance-{arm}.sources", clean, accepted)
    base = files(accepted)
    file = "src/lib.rs" if arm == "rust" else "unseeded.cpp"
    wrappers = "\n".join(source_wrapper(arm, symbol) for symbol in symbols)
    passing = dict(base, **{file: base[file]+wrappers.encode()})
    broken = wrappers.replace(" = 0;", " = 1;").encode()
    faulty = dict(base, **{file: base[file]+broken})
    project = work/"history"
    project.mkdir()
    head = initialize(project, passing, faulty)
    patches = [patch for _, _, patch in candidates(project, head)]
    if len(patches) != 2*len(symbols):
        raise ValueError("the four scalar edits must be visible to ordinary Git")
    if preserve_reference:
        ancestry, _ = gate_image(arm, work, "ancestor", binary, passing, (), data, symbols)
        if ancestry != expected:
            raise ValueError("ancestral text candidate does not match the independent oracle")
        expected = ancestry
    before, _ = gate_image(arm, work, "fault", binary, faulty, (), data, symbols)
    if not all(actual[0] == wrap(want[0]+1) for actual, want in zip(before, expected, strict=True)):
        raise ValueError("wrong fault against the common old test")
    selected = {}
    observed = []
    for i, patch in enumerate(patches):
        candidate, _ = gate_image(arm, work, i, binary, faulty, [patch], data, symbols)
        groups = [j for j, (actual, want) in enumerate(zip(candidate, expected, strict=True))
                  if actual[0] == want[0] and before[j][0] != want[0]]
        if len(groups) != 1:
            raise ValueError((i, candidate))
        group, = groups
        observed.append(dict(hunk=i, example=group, observed=candidate[group]))
        if candidate[group] == expected[group]:
            if group in selected:
                raise ValueError("the shared example failed to distinguish the text candidates")
            selected[group] = patch
    if sorted(selected) != list(range(len(symbols))):
        raise ValueError(selected.keys())
    after, image = gate_image(arm, work, "combined", binary, faulty, selected.values(), data, symbols)
    if after != expected:
        raise ValueError(after)
    return dict(hunks=len(patches), observed=observed, derived_from_ancestor=preserve_reference,
                external=grade(image, oracle, symbols))


def investigate(binary, baseline, work, symbols, compare_text, preserve_reference):
    path, groups, old_count = prepare(binary, work/"project", symbols)
    batch = len(groups) > 1
    git(path.parent, "init", "-b", "main", "--quiet")
    reference = commit(path.parent, "Passing profiles with seed-zero examples", PROJECT)
    edits = [dict(op="replace", id=node, node=dict(kind="i32", value=1))
             for _, candidates in groups for node in candidates]
    fault = apply(binary, path, edits)
    commit(path.parent, "Introduce interacting regressions", PROJECT)
    broken = path.read_bytes()
    state = json.loads(broken)
    refs = [state["byte_fixtures"]["requirements"][str(source)] for source, _ in groups]
    ref, = refs[0]
    data = b64decode(state["byte_fixtures"]["content"][ref["sha256"]], validate=True)
    if (ref["index"] != 0 or not all(pair == [ref] for pair in refs)
            or len(data) != 1024*1024 or sha256(data).hexdigest() != ref["sha256"]):
        raise ValueError("the examples must share the same 1 MiB input")
    oracle, _ = reference_data()
    offset, = [offset for length, offset, seed in oracle if length == len(data) and seed == 1
               and bytes(fixture_bytes(length, offset)) == data]
    expected = oracle[len(data), offset, 1]

    request = dict(revision=fault["revision"])
    old_reply, old = call(baseline, path, "recover", request)
    reply, question = (old_reply, old) if preserve_reference else call(binary, path, "recover", request)
    if not old_reply["isError"] or not reply["isError"] or path.read_bytes()!=broken:
        raise ValueError((old, question))
    prior_groups = groups if preserve_reference else groups[:1]
    prior_candidates = [node for _, candidates in prior_groups for node in candidates]
    if [d["node"] for d in old["diagnostics"]] != prior_candidates:
        raise ValueError(old)
    if not batch and not preserve_reference and any("distinguishing_example" in d for d in old["diagnostics"]):
        raise ValueError(old)

    diagnostics = question["diagnostics"]
    argument = dict(position=1, value=1)
    selected = [candidates[0] for _, candidates in groups]
    all_candidates = [node for _, candidates in groups for node in candidates]
    if [d["node"] for d in diagnostics] != all_candidates:
        raise ValueError(question)
    choices = []
    intent = "The disabled profiles preserve the original return values on distinguishing inputs"
    for index, (source, (left, _)) in enumerate(groups):
        pair = diagnostics[2*index:2*index+2]
        for diagnosis, result in zip(pair, (expected, wrap(expected + 1)), strict=True):
            observed = diagnosis["distinguishing_example"]
            if (diagnosis["code"] != "ambiguous_snapshot_repair"
                    or diagnosis["recovery_reference"] != reference
                    or (batch and diagnosis["repair_group"] != left)
                    or observed["with_argument"] != argument
                    or observed["from_requirement"] != source
                    or observed["revision"] != fault["revision"]
                    or observed["observed"] != result or "inputs" in observed):
                raise ValueError(question)
        choices.append(dict(from_requirement=source, with_argument=argument, expected_result=expected,
                            statement=intent))

    comparison = dict(baseline_question=old)
    one = dict(**request, retain_example=dict(reference_commit=reference, example=choices[0]))
    if batch and not preserve_reference:
        reply, partial = call(baseline, path, "recover", one)
        if (not reply["isError"] or path.read_bytes() != broken
                or [d["node"] for d in partial["diagnostics"]] != list(groups[1][1])):
            raise ValueError(partial)
        comparison["baseline_partial_reply"] = partial
    explicit = (dict(**request, retain_example=dict(reference_commit=reference, examples=choices))
                if batch else one)
    if preserve_reference:
        reply, manual_receipt = call(baseline, path, "recover", explicit)
        if reply["isError"]:
            raise ValueError(manual_receipt)
        manually_verified = path.read_bytes()
        path.write_bytes(broken)
        answer = dict(**request, preserve_reference=intent)
        comparison.update(manual_answer_bytes=json_bytes(explicit), calls=dict(explicit=2, preserve_reference=1))
    else:
        answer = explicit
    reply, receipt = call(binary, path, "recover", answer)
    if reply["isError"]:
        raise ValueError(receipt)
    if preserve_reference:
        if receipt["example_expectation_source"]!="reference" or path.read_bytes()!=manually_verified:
            raise ValueError("the direct recovery differs from the verified explicit responses")
        comparison.update(example_expectation_source="reference", same_final_snapshot=True)
    repair = receipt["snapshot_repair"]
    applied = repair["nodes"] if batch else [repair["node"]]
    new_examples = repair["retained_examples"] if batch else [repair["retained_example"]]
    saved = json.loads(path.read_bytes())
    changed = [int(id) for id, node in state["nodes"].items() if saved["nodes"].get(id) != node]
    if (applied != selected or changed != selected or repair["native_trials"] != len(all_candidates)
            or len(new_examples) != len(groups) or len(receipt["verified_requirements"]) != old_count+len(groups)):
        raise ValueError(receipt)
    for id in map(str, new_examples):
        if (not saved["nodes"][id]["retained"] or saved["nodes"][id]["inputs"] != [1]
                or saved["byte_fixtures"]["requirements"][id] != [ref]):
            raise ValueError("the new example should preserve the input buffer and vary only the seed")

    image = build_library("mizume", path.parent, work/"native", binary)
    result = dict(buffer_bytes=len(data), buffer_sha256=ref["sha256"], **comparison,
                  question=question, answer=answer, question_bytes=json_bytes(question),
                  answer_bytes=json_bytes(answer), repair=repair, verified=len(receipt["verified_requirements"]),
                  external=grade(image, oracle, symbols))
    if compare_text:
        expected_outputs = [[oracle[len(data), offset, seed] for seed in (0, 1)] for _ in symbols]
        result["controls"] = {arm: control(arm, work/arm, binary, symbols, data, expected_outputs, oracle,
                                           preserve_reference)
                              for arm in ("rust", "cpp")}
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--baseline",type=Path,required=True,help="Prior recovery binary, d2b4a02, 17b0abd for --batch or 78b6cd6 for --preserve-reference")
    parser.add_argument("--batch",action="store_true",help="Exercise two independent XXH32 profiles.")
    parser.add_argument("--controls",action="store_true",help="Run Rust/C++ Git hunk controls on the same fixture.")
    parser.add_argument("--preserve-reference",action="store_true",help="Derive the answers in one call from the passing ancestor.")
    args = parser.parse_args()
    binary,baseline = args.binary.resolve(),args.baseline.resolve()
    with TemporaryDirectory() as directory:
        symbols = BATCH_SYMBOLS if args.batch else (SYMBOL,)
        result = investigate(binary, baseline, Path(directory), symbols, args.controls, args.preserve_reference)
        print(json.dumps(dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),
                              baseline_sha256=sha256(baseline.read_bytes()).hexdigest(),**result),indent=2))


if __name__=="__main__":
    main()
