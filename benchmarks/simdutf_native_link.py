"""Link Coctra objects against the public simdutf releases and check their C clients."""

import argparse
import ctypes
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from api_migration import GraphEdits, ROOT
from provenance.simdutf_observations import VERSIONS, build_probe, read_observations, run, utf16_inputs
from simdutf_compatibility import DETAILS_VERSION, LEGACY_VERSION, SENTINEL, STATUS, check_legacy_c_facade, request, writable


ADAPTER = Path(__file__).with_name("provenance") / "simdutf_ffi.cpp"


def declare_route(graph, name, imported, extra_output=False):
    abi = ["const_bytes", "mutable_bytes"]
    types = [("source", "byte_view"), ("output", "byte_output")]
    returns = "size"
    if extra_output:
        abi.append("mutable_bytes")
        types.append(("metadata", "byte_output"))
        returns = "i32"
    signature = dict(params=abi, returns=returns)
    target = graph.node("c_import", symbol=imported, signature=signature)
    parameters = [graph.node("parameter", name=param, ty=ty) for param, ty in types]
    result = graph.node("unsafe_c_call", **{"import":target,"args":[graph.read(p) for p in parameters]})
    function = graph.node("function", name=name, params=parameters, returns=returns,
                          body=graph.node("block", statements=[]), result=result)
    graph.node("c_export", symbol=name, function=function, signature=signature)
    return function


def link(cxx, version_directory, object_file, destination, details):
    archive = version_directory / "out/src/libsimdutf.a"
    run(cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-dynamiclib",
        f"-DCOCTRA_SIMDUTF_DETAILS={int(details)}", "-I", version_directory / "include",
        object_file, ADAPTER, archive, "-o", destination)
    return {"commit":VERSIONS[version_directory.name][0],"archive_sha256":sha256(archive.read_bytes()).hexdigest()}


def check_details(path, reference, fixtures):
    library = ctypes.CDLL(str(path))
    native = library.convert_details
    native.argtypes = (ctypes.c_void_p, ctypes.c_size_t) * 3
    native.restype = ctypes.c_int32
    for (label, limit), row in reference.items():
        capacity = int(limit)
        data = fixtures[label]
        output = ctypes.create_string_buffer(bytes([SENTINEL]) * (capacity + 2), capacity + 2)
        counts = ctypes.create_string_buffer(bytes([SENTINEL]) * 18, 18)
        reason, consumed, written, _, payload = row[2:]
        status = native(data, len(data), ctypes.byref(output,1), capacity, ctypes.byref(counts,1), 16)
        expected_bytes = bytes(writable(bytes.fromhex(payload), capacity)["output"]["expected"])
        actual_counts = (int.from_bytes(counts.raw[1:9],"little"), int.from_bytes(counts.raw[9:17],"little"))
        if (status != STATUS[reason] or actual_counts != (int(consumed),int(written))
                or output.raw[1:-1] != expected_bytes or output.raw[0] != SENTINEL or output.raw[-1] != SENTINEL
                or counts.raw[0] != SENTINEL or counts.raw[-1] != SENTINEL):
            raise ValueError(f"incorrect linked detailed observation at {label} capacity {capacity}")
    return len(reference)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="local simdutf repository with v9.1.0 and v9.2.0")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    parser.add_argument("--cxx", default="clang++")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="coctra-simdutf-link-") as directory:
        root = Path(directory).resolve()
        versions = (LEGACY_VERSION, DETAILS_VERSION)
        probes = {version:build_probe(args.repository.resolve(), root / version, args.cxx, version) for version in versions}
        older, _ = read_observations(probes[LEGACY_VERSION])
        newer, _ = read_observations(probes[DETAILS_VERSION])
        fixtures = utf16_inputs(probes[DETAILS_VERSION])
        legacy, details = older["utf16"], newer["utf16"]
        if legacy.keys() != details.keys() or any(row != details[key][:2] for key, row in legacy.items()):
            raise ValueError("the releases disagree about a legacy observable")

        graph = root / "simdutf.spg.json"
        initial = GraphEdits()
        public = declare_route(initial, "convert_prefix", "coctra_simdutf_legacy")
        initial.node("module", name="codec", functions=[public], exports=[public])
        initial.commit(binary, graph)
        baseline = root / "legacy.spg.json"
        baseline.write_bytes(graph.read_bytes())
        object_file = root / "legacy.o"
        request(binary, graph, "build", artifact="object", output=object_file.name)
        same_object = sha256(object_file.read_bytes()).hexdigest()
        outcomes = {}
        for version in versions:
            library = root / f"legacy-{version}.dylib"
            outcomes[version] = link(args.cxx, root / version, object_file, library, False)
            outcomes[version]["legacy_client"] = check_legacy_c_facade(library, fixtures, legacy, details)
        if sha256(object_file.read_bytes()).hexdigest() != same_object or graph.read_bytes() != baseline.read_bytes():
            raise ValueError("the legacy object and its SPG should be unchanged across linking")

        snapshot = json.loads(graph.read_bytes())
        edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
        extended = declare_route(edits, "convert_details", "coctra_simdutf_details", extra_output=True)
        module, = [int(k) for k,n in snapshot["nodes"].items() if n["kind"] == "module"]
        edits.requests.append(dict(op="replace",id=module,node=dict(kind="module",name="codec",
                                   functions=[public,extended],exports=[public,extended])))
        request(binary, graph, "apply", revision=snapshot["revision"], edits=edits.requests[1:])
        report = request(binary, graph, "review", base=baseline.name, section="prior_c_abi")
        if report["items"] or report["prior_c_abi"]["preserved"] != 1:
            raise ValueError("adding an API should preserve the old declaration")
        upgraded = root / "detailed.o"
        request(binary, graph, "build", artifact="object", output=upgraded.name)
        linked = root / "with-details.dylib"
        link(args.cxx, root / DETAILS_VERSION, upgraded, linked, True)
        extra = {"declared_c_abi":report["prior_c_abi"],"legacy_client":check_legacy_c_facade(linked, fixtures, legacy, details),
                 "detailed_client":check_details(linked, details, fixtures)}

    print(json.dumps({"one_legacy_object_sha256":same_object,"legacy_links":outcomes,"with_details":extra,
                      "cxx":run(args.cxx,"--version").decode().splitlines()[0]},indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
