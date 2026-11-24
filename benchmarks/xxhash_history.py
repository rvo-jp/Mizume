"""Keep a new public API and optimized byte reads while repairing a separate XXH32 regression."""
import argparse
import ctypes
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from api_migration import GraphEdits, ROOT, submit
from literal_repair_replay import call
from migration_transport import rpc_request
from native_process import measured
from public_migration import wrap
from upstream_abi import output
from xxhash_contracts import example_edits, fixture_bytes, reference_data, word_edit
from xxhash_migration import LIB, UPSTREAM, core, link_original_client, read_client, sha


UNSEEDED_PROBES = ((1, 1), (17, 3))


def add_unseeded(graph, target, oracle):
    state = json.loads(graph.read_bytes())
    nodes = state["nodes"]
    module, = [(int(i), n) for i, n in nodes.items() if n["kind"] == "module" and target in n["exports"]]
    module_id, old = module
    e = GraphEdits(state["revision"], state["next_id"])
    data = e.node("parameter", name="bytes", ty="byte_view")
    wrapper = e.function("unseeded", [data], e.node("call", function=target, args=[e.read(data), e.integer(0)]))
    e.requests.append({"op":"replace", "id":module_id, "node":{
        **old, "functions":[*old["functions"],wrapper], "exports":[*old["exports"],wrapper]}})
    e.node("c_export", function=wrapper, symbol="XXH32_unseeded", signature={"params":["const_bytes"],"returns":"u32"})
    for length, offset in UNSEEDED_PROBES:
        fixture = fixture_bytes(length, offset)
        e.node("requirement", retained=True, statement=f"Default seed is zero for {length} bytes",
               targets=[wrapper], inputs=[fixture], expected_result=oracle[length,offset,0])
    return [*word_edit(nodes), *e.requests[1:]]


def external(graph, binary, stage, original, oracle, data):
    directory = graph.parent / stage
    directory.mkdir()
    library = directory / LIB
    submit(binary, graph, [{"op":"compile", "artifact":"dylib", "output":str(library)}])
    return check_consumers(directory, original, oracle, data, stage == "fault")


def check_consumers(directory, original, oracle, data, expect_fault, unseeded=True):
    library = directory / LIB
    client = Path(shutil.copy2(original, directory / "client"))
    if sha(client) != sha(original):
        raise ValueError("the pre-migration consumer changed")
    public = read_client(client)
    observations = {"original":public}
    if unseeded:
        lib = ctypes.CDLL(str(library))
        default = lib.XXH32_unseeded
        default.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
        default.restype = ctypes.c_uint32
        observations["unseeded"] = {(n,o,0): default(ctypes.byref(data,o), n) for n,o,seed in public if seed == 0}
    report = {}
    for name, readings in observations.items():
        failures = {key for key,bits in readings.items() if wrap(bits) != oracle[key]}
        if (any(key[0] < 16 for key in failures) or bool(failures) != expect_fault
                or any(bits != public[key] for key,bits in readings.items())):
            raise ValueError("external consumers disagree about the specified change")
        packed = b"".join(bits.to_bytes(4, "big") for bits in readings.values())
        report[name] = {"cases":len(readings), "failures":len(failures), "results_sha256":hashlib.sha256(packed).hexdigest()}
    return report


def edit_graph(binary, graph, edits, verify=True):
    revision = json.loads(graph.read_bytes())["revision"]
    result, receipt = call(binary,graph,"apply",{"revision":revision,"edits":edits,"verify":verify})
    if result["isError"]:
        raise ValueError(receipt)
    return receipt


def approved_graph(root, binary, oracle, registered):
    core(root,binary,"migrated",direct=True)
    graph = root / "mix.spg.json"
    if sha(graph) != registered:
        raise ValueError("unexpected initial SPG")
    target, count, examples = example_edits(graph,oracle)
    edit_graph(binary,graph,examples)
    baseline = root / "passing.spg.json"
    shutil.copyfile(graph, baseline)
    edit_graph(binary,graph,add_unseeded(graph,target,oracle))
    return graph, baseline, count


def inject_graph_fault(binary, graph, count):
    edit_graph(binary,graph,[{"op":"replace","id":count,"node":{"kind":"i32","value":14}}],verify=False)


def run_history(binary, checkout):
    if output("git","rev-parse","HEAD",cwd=checkout) != UPSTREAM or output("git","status","--porcelain",cwd=checkout):
        raise ValueError("expected the registered clean xxHash checkout")
    oracle, registered = reference_data()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        graph, baseline, count = approved_graph(root,binary,oracle,registered)
        baseline_hash = sha(baseline)
        approved = json.loads(graph.read_bytes())
        upstream = root / "upstream"
        upstream.mkdir()
        lib = upstream / LIB
        output("clang","-O2","-std=c17","-dynamiclib",checkout/"xxhash.c","-Wl,-install_name,@rpath/"+LIB,"-o",lib)
        client = link_original_client(upstream,checkout,lib)
        if {k:wrap(v) for k,v in read_client(client).items()} != oracle:
            raise ValueError("upstream differs from registered examples")
        data = ctypes.create_string_buffer(bytes((131*i+i//251)%256 for i in range(1048576+3)))
        stages = {"approved":external(graph,binary,"approved",client,oracle,data)}
        inject_graph_fault(binary,graph,count)
        stages["fault"] = external(graph,binary,"fault",client,oracle,data)
        current = json.loads(graph.read_bytes())
        old = json.loads(baseline.read_bytes())
        changed = {i for i in old["nodes"].keys() & current["nodes"].keys() if old["nodes"][i] != current["nodes"][i]}
        diff = {"updated":len(changed), "added":len(current["nodes"].keys()-old["nodes"].keys()),
                "removed":len(old["nodes"].keys()-current["nodes"].keys())}
        request = rpc_request("apply",{"revision":current["revision"],"edits":[
            {"op":"repair_from_snapshot","reference":baseline.name}]})
        with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as response:
            source.write(request)
            source.seek(0)
            code, metrics = measured([binary,"mcp",graph],stdin=source,stdout=response)
            response.seek(0)
            _, reply = map(json.loads,response)
        result = reply["result"]
        receipt = json.loads(result["content"][0]["text"])
        ids = sorted(int(i) for i,n in approved["nodes"].items() if n["kind"]=="requirement")
        if (code or result["isError"] or receipt["snapshot_repair"]["node"] != count
                or receipt["verified_requirements"] != ids):
            raise ValueError(receipt)
        restored = json.loads(graph.read_bytes())
        if restored.pop("revision") != approved.pop("revision")+2 or restored != approved:
            raise ValueError("repair altered a legitimate intervening change")
        stages["restored"] = external(graph,binary,"restored",client,oracle,data)
        if sha(baseline) != baseline_hash:
            raise ValueError("the repair modified the reference snapshot")
        if stages["restored"] != stages["approved"]:
            raise ValueError("repaired library differs from the approved library")
        return {"binary_sha256":sha(binary),"reference_sha256":sha(baseline),"upstream":UPSTREAM,"client_sha256":sha(client),
                "diff_from_reference":diff,"receipt":receipt,"stages":stages,"repair_process":metrics}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xxhash",type=Path,required=True)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/coctra")
    args = parser.parse_args()
    print(json.dumps(run_history(args.binary.resolve(),args.xxhash.resolve()),indent=2))
