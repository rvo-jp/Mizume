"""Select an approved XXH32 API implementation from retained examples."""
from argparse import ArgumentParser
from base64 import b64decode
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from api_migration import GraphEdits, ROOT
from branch_merge_trials import fixture_example
from history_patch_controls import history
from integrated_maintenance import build_library
from literal_repair_replay import call
from migration_replay import restore
from native_example_batch_trials import workload
from xxhash_contracts import fixture_bytes, reference_data
from xxhash_examples import check, oracle_examples

NEW_SYMBOL = "XXH32_compatibility_profile"
WRAPPERS = {"XXH32_unseeded":0,"XXH32_record":1}


def grade(binary, arm, project, directory):
    image = build_library(arm,project,directory,binary)
    cases = oracle_examples(reference_data()[0],fixture_bytes,WRAPPERS|{NEW_SYMBOL:1})
    results = check(image,cases)
    if not all(row["passed"] for row in results):
        raise ValueError("the selected profile does not match independent native consumers")
    return dict(Counter(row["symbol"] for row in results))


def experiment(binary, work):
    graph, _ = workload(work/"application",binary,480)
    initial = json.loads(graph.read_bytes())
    nodes = initial["nodes"]
    delegate, = [node for node in nodes.values() if node.get("symbol") == "XXH32_record"]
    library, = [int(id) for id,node in nodes.items()
                if node["kind"]=="module" and delegate["function"] in node["exports"]]
    e = GraphEdits(initial["revision"],initial["next_id"])
    params = [e.node("parameter",name="data",ty="byte_view")]
    hole = e.node("hole",ty="i32")
    target = e.function("compatibility_profile",params,hole)
    e.node("module",name="application",functions=[target],exports=[target])
    symbol = e.node("c_export",symbol=NEW_SYMBOL,function=target,signature=delegate["signature"])
    from_example, expected = fixture_example(graph,1)
    seed = dict(op="derive_example", from_requirement=from_example,function=target,
                statement="Keep the previously recorded hash for this input",inputs=[dict(from_input=0)],
                expected_result=expected,retained=True)
    reply, stage = call(binary,graph,"apply",dict(revision=initial["revision"],edits=[*e.requests[1:],seed]))
    if reply["isError"]:
        raise ValueError(stage)
    before = json.loads(graph.read_bytes())
    start = monotonic()
    request = dict(op="complete_call",function=target,library=library)
    reply, result = call(binary,graph,"apply",dict(revision=stage["revision"],edits=[request]))
    seconds = monotonic()-start
    if reply["isError"]:
        raise ValueError(result)
    receipt = result["completed_call"]
    if (receipt != dict(function=target,hole=hole,callee=delegate["function"],native_trials=2)
            or len(result["verified_requirements"])!=493):
        raise ValueError(result)
    after = json.loads(graph.read_bytes())
    changed = [int(id) for id,node in before["nodes"].items() if node!=after["nodes"].get(id)]
    if changed!=[hole] or after["nodes"][str(symbol)]!=before["nodes"][str(symbol)]:
        raise ValueError("the candidate changed nodes outside the requested Hole")
    fixture, = initial["byte_fixtures"]["requirements"][str(from_example)]
    payload = b64decode(initial["byte_fixtures"]["content"][fixture["sha256"]],validate=True)
    external = grade(binary,"coctra",graph.parent,work/"native")
    return (dict(request=request,source_example=from_example,seconds=seconds,completed=receipt,
                 native_requirements=len(result["verified_requirements"]),external_calls=external,
                 changed_existing_nodes=changed), payload, expected & 0xffffffff)


def control(binary, arm, directory, payload, wanted):
    directory.mkdir()
    _, _, accepted = history(arm,directory)
    project = directory/"project"
    restore(ROOT/f"docs/measurements/integrated-maintenance-{arm}.sources",accepted,project)
    image = build_library(arm,project,directory/"before",binary)
    choices = check(image,[dict(symbol=name,bytes=payload,expected=wanted) for name in WRAPPERS])
    selected, = [row["symbol"] for row in choices if row["passed"]]
    if arm=="rust":
        path = project/"src/lib.rs"
        forwarding = f'''
#[no_mangle]
pub unsafe extern "C" fn {NEW_SYMBOL}(data: *const u8, len: usize) -> u32 {{
    unsafe {{ {selected}(data.cast(), len) }}
}}
'''
    else:
        path = project/"unseeded.cpp"
        forwarding = f'''
extern "C" XXH32_hash_t {NEW_SYMBOL}(const void *data, size_t size) {{
    return {selected}(data, size);
}}
'''
    with path.open("a") as output:
        output.write(forwarding)
    return dict(choices=choices,selected=selected,external_calls=grade(binary,arm,project,directory/"checked"))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/coctra")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        root = Path(temp)
        binary = args.binary.resolve()
        coctra, payload, wanted = experiment(binary,root)
        controls = {arm:control(binary,arm,root/arm,payload,wanted) for arm in ("rust","cpp")}
        print(json.dumps(dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),coctra=coctra,
                              input_bytes=len(payload),controls=controls),indent=2))


if __name__=="__main__":
    main()
