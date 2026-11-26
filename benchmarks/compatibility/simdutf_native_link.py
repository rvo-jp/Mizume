"""Link Mizume objects against the public simdutf releases and check their C clients."""

import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.provenance.simdutf_observations import VERSIONS, build_library, build_probe, read_observations, run, utf16_inputs
from benchmarks.compatibility.simdutf_compatibility import DETAILS_VERSION, LEGACY_VERSION, SENTINEL, STATUS, check_legacy_c_facade, request, writable


ADAPTER = Path(__file__).resolve().parents[1] / "provenance" / "simdutf_ffi.cpp"


def declare_route(graph, name, imported, extra_output=False, archive=None):
    abi = ["const_bytes", "mutable_bytes"]
    types = [("source", "byte_view"), ("output", "byte_output")]
    returns = "size"
    if extra_output:
        abi.append("mutable_bytes")
        types.append(("metadata", "byte_output"))
        returns = "i32"
    signature = dict(params=abi, returns=returns)
    dependency = {} if archive is None else {"archive":archive}
    target = graph.node("c_import", symbol=imported, signature=signature, **dependency)
    parameters = [graph.node("parameter", name=param, ty=ty) for param, ty in types]
    result = graph.node("unsafe_c_call", **{"import":target,"args":[graph.read(p) for p in parameters]})
    function = graph.node("function", name=name, params=parameters, returns=returns,
                          body=graph.node("block", statements=[]), result=result)
    boundary = graph.node("c_export", symbol=name, function=function, signature=signature)
    return function, boundary


def link(cxx, version_directory, object_file, destination, details, interface):
    archive = version_directory / "out/src/libsimdutf.a"
    run(cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-dynamiclib",
        f"-DMIZUME_SIMDUTF_DETAILS={int(details)}", "-I", version_directory / "include", "-include", interface,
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


def prepare_archive(cxx, version_directory, authorized, details, interface=None):
    adapter = version_directory / "adapter.o"
    declarations = [] if interface is None else ["-include", interface]
    run(cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-c",
        f"-DMIZUME_SIMDUTF_DETAILS={int(details)}", "-I", version_directory / "include", *declarations,
        ADAPTER, "-o", adapter)
    with TemporaryDirectory(prefix=".simdutf-", dir=authorized) as stage:
        combined = Path(stage) / "adapter.a"
        run("libtool", "-static", "-D", "-o", combined, adapter, version_directory / "out/src/libsimdutf.a")
        digest = sha256(combined.read_bytes()).hexdigest()
        installed = authorized / f"{digest}.a"
        try:
            installed.hardlink_to(combined)
        except FileExistsError:
            if installed.is_symlink() or sha256(installed.read_bytes()).hexdigest() != digest:
                raise ValueError(f"different archive already exists at {installed}")
    return digest


def add_pinned_examples(graph, target, fixtures, legacy, details, detailed):
    for (label, limit), row in details.items():
        capacity = int(limit)
        reason, consumed, written, _, output = row[2:]
        if detailed:
            counts = int(consumed).to_bytes(8,"little") + int(written).to_bytes(8,"little")
            inputs = [writable(bytes.fromhex(output), capacity), writable(counts,16)]
            expected = STATUS[reason]
        else:
            count, output = legacy[label, limit]
            output_fixture = (writable(bytes.fromhex(output), capacity) if reason != "surrogate"
                              else {"output":{"initial":[SENTINEL]*capacity}})
            inputs = [output_fixture]
            expected = {"size":int(count)}
        graph.node("requirement", statement=f"Keep {label} capacity {limit}", targets=[target],
                   inputs=[list(fixtures[label]),*inputs], expected_result=expected, retained=True)


def verify_pinned_executable(binary, root, first, next_, fixtures, legacy):
    root = root / "converter"
    root.mkdir()
    source = root / "converter.spg.json"
    graph = GraphEdits()
    signature = dict(params=["const_bytes","mutable_bytes"],returns="size")
    imported = dict(kind="c_import",symbol="mizume_simdutf_legacy",signature=signature,archive=first)
    foreign = graph.node(**imported)
    src = graph.node("parameter",name="input",ty="path")
    dst = graph.node("parameter",name="output",ty="path")
    cap = graph.node("parameter",name="capacity",ty="i32")
    data = graph.node("byte_buffer",name="source_bytes",source=graph.read(src))
    converted = graph.node("byte_buffer",name="converted_bytes")
    initialize = graph.node("append_repeated_byte",buffer=converted,value=graph.integer(SENTINEL),count=graph.read(cap))
    views = [graph.node("buffer_view",buffer=data), graph.node("buffer_view",buffer=converted,writable=True)]
    decode = graph.node("unsafe_c_call", **{"import":foreign,"args":views})
    written = graph.node("let",name="written",ty="size",value=decode)
    shorten = graph.node("truncate_bytes",buffer=converted,length=graph.read(written))
    save = graph.node("save_bytes",buffer=converted,path=graph.read(dst))
    body = graph.node("block",statements=[data,converted,initialize,written,shorten,save])
    entry = graph.node("function", name="convert_file", params=[src,dst,cap], body=body,
                       returns="i32",result=graph.integer(0))
    graph.requests.append(dict(op="set_entry",entry=entry))
    graph.commit(binary,source)

    snapshot = json.loads(source.read_bytes())
    cases = GraphEdits(snapshot["revision"],snapshot["next_id"])
    for (label, limit), (_, output) in legacy.items():
        cases.node("requirement",statement=f"Convert file {label} with capacity {limit}",targets=[entry],
                   inputs=["input.utf16le","output.utf8",int(limit)],exit_code=0,retained=True,
                   files={"setup":{"input.utf16le":list(fixtures[label])},
                          "expect":{"output.utf8":list(bytes.fromhex(output))}})
    old = request(binary,source,"deliver",revision=1,output="convert-v91",edits=cases.requests[1:])
    git(root,"init","--quiet")
    git(root,"add","--",source.name)
    git(root,"commit","--quiet","-m","Approve converter using simdutf v9.1.0")
    baseline = git(root,"rev-parse","HEAD").stdout.strip()
    new = request(binary,source,"deliver",revision=2,output="convert-v92",
                  preserve_from=baseline,
                  edits=[dict(op="replace",id=foreign,node=dict(imported,archive=next_))])
    for publication in (old,new):
        if publication["artifact"]["status"] != "published" or len(publication["verified_requirements"]) != len(legacy):
            raise ValueError("all accepted output files must be verified in the published executable")
    history = request(binary,source,"review",base_commit=baseline,section="prior_summary",
                      example_scope="affected",compare_baseline=True)
    if history["baseline_comparison"]["passes_in_both"] != len(legacy):
        raise ValueError("executable review did not compare all unchanged file requirements")
    approved = new["preservation"]
    if (approved["base_commit"] != baseline or approved["checks"]["status"] != "passed" or
            approved["checks"]["baseline_comparison"] != history["baseline_comparison"]):
        raise ValueError("the release did not receive the same verification against its approved baseline")

    example = root / "user-file.utf16le"
    example.write_bytes(fixtures["mixed"])
    for version, executable in ((LEGACY_VERSION,"convert-v91"),(DETAILS_VERSION,"convert-v92")):
        output = root / f"converted-{version}.utf8"
        run(root / executable,example,output,"7")
        if output.read_bytes() != bytes.fromhex(legacy["mixed","7"][1]):
            raise ValueError("the published program produced a different output file")
    return {"verified_file_examples_per_release":len(legacy),"paired_review":history["baseline_comparison"],
            "published_executables_checked":2,"approved_baseline":approved}


def compare_c_replay(before, after, graph, library, arguments):
    original = graph.read_bytes()
    outcomes = {}
    trials = []
    binaries = {"before": before, "after": after}
    for repetition in range(5):
        order = tuple(binaries) if repetition % 2 == 0 else tuple(reversed(binaries))
        seconds = {}
        for arm in order:
            start = monotonic()
            receipt = request(binaries[arm], graph, "deliver", **arguments)
            seconds[arm] = round(monotonic() - start, 6)
            if receipt["artifact"]["status"] != "published" or not library.is_file():
                raise ValueError("a replay comparison did not publish its tested library")
            outcome = (receipt, sha256(library.read_bytes()).hexdigest(), graph.read_bytes())
            outcomes.setdefault(arm, outcome)
            if outcomes[arm] != outcome:
                raise ValueError("repeating the same replay changed its outcome")
            library.unlink()
            graph.write_bytes(original)
        trials.append({"order": order, "seconds": seconds})
    if outcomes["before"] != outcomes["after"]:
        raise ValueError("reusing the release checks changed the graph, receipt or library bytes")
    return {"trials": trials, "binary_sha256": {name: sha256(path.read_bytes()).hexdigest()
                                                for name, path in binaries.items()},
            "library_sha256": outcomes["after"][1]}


def verify_pinned(binary, root, cxx, fixtures, legacy, details, interfaces, comparison=None):
    authorized = root / "authorized"
    authorized.mkdir()
    previous, next_ = (prepare_archive(cxx, root / version, authorized, version == DETAILS_VERSION, interfaces[version])
                       for version in (LEGACY_VERSION, DETAILS_VERSION))
    project = root / "pinned"
    project.mkdir()
    graph = project / "pinned.spg.json"
    start = GraphEdits()
    public, legacy_boundary = declare_route(start, "convert_prefix", "mizume_simdutf_legacy", archive=previous)
    module = start.node("module", name="codec", functions=[public], exports=[public])
    add_pinned_examples(start, legacy_boundary, fixtures, legacy, details, detailed=False)
    start.commit(binary,graph)
    git(project,"init","--quiet")
    git(project,"add","--",graph.name)
    git(project,"commit","--quiet","-m","Approve pinned simdutf C facade")
    baseline = git(project,"rev-parse","HEAD").stdout.strip()
    original = json.loads(graph.read_bytes())
    prior_import, = [int(key) for key,node in original["nodes"].items() if node["kind"] == "c_import"]
    repin = dict(op="replace",id=prior_import,node={**original["nodes"][str(prior_import)],"archive":next_})
    with patch.dict(os.environ,{"MIZUME_NATIVE_ARCHIVES":str(authorized)}):
        initial = request(binary,graph,"verify",summary=True)
        if initial["native_checks"] != len(legacy) or initial["failed"]:
            raise ValueError("the pinned baseline did not reproduce the released legacy checks")
        transition = request(binary,graph,"apply",revision=1,verify=True,edits=[repin])
        if len(transition["verified_requirements"]) != len(legacy):
            raise ValueError("pin change must verify all existing contracts")
        history = request(binary,graph,"review",base_commit=baseline,section="prior_summary",
                          example_scope="affected",compare_baseline=True)
        if history["example_scope"]["selected"] != len(legacy) or history["baseline_comparison"]["passes_in_both"] != len(legacy):
            raise ValueError("the review should execute each archived dependency revision")

        snapshot = json.loads(graph.read_bytes())
        edits = GraphEdits(snapshot["revision"],snapshot["next_id"])
        detailed, detailed_boundary = declare_route(edits,"convert_details","mizume_simdutf_details",
                                                    extra_output=True,archive=next_)
        add_pinned_examples(edits,detailed_boundary,fixtures,legacy,details,detailed=True)
        exports = [public,detailed]
        edits.requests.append(dict(op="replace",id=module,node=dict(snapshot["nodes"][str(module)],
                                  functions=exports,exports=exports)))
        library = project / "pinned.dylib"
        arguments = dict(revision=2, artifact="dylib", output=library.name, preserve_from=baseline,
                         edits=edits.requests[1:])
        evidence = {} if comparison is None else {
            "c_replay_comparison": compare_c_replay(comparison, binary, graph, library, arguments)
        }
        accepted = request(binary, graph, "deliver", **arguments)
        if len(accepted["verified_requirements"]) != len(legacy) + len(details):
            raise ValueError("recorded old and detailed outputs must both pass before committing")
        if (accepted["artifact"]["status"] != "published"
                or accepted["preservation"]["checks"]["baseline_comparison"] != history["baseline_comparison"]):
            raise ValueError("publication must verify both the approved and newly exposed C contracts")
        exported = sorted(run("nm","-gjU",library).decode().splitlines())
        if exported != ["_convert_details","_convert_prefix"]:
            raise ValueError("the distributed library must export exactly the declared C entry points")
        return {**evidence,"pinned_adapter_archive_sha256":{LEGACY_VERSION:previous,DETAILS_VERSION:next_},
                "verified_after_migration":len(accepted["verified_requirements"]),
                "c_boundaries_exercised":["convert_prefix","convert_details"],
                "approved_library_baseline":accepted["preservation"],
                "exported_mach_o_symbols":exported,
                "review_of_pin_change":history["baseline_comparison"],
                "external_legacy_client":check_legacy_c_facade(library,fixtures,legacy,details),
                "external_detailed_client":check_details(library,details,fixtures),
                "executable":verify_pinned_executable(binary,root,previous,next_,fixtures,legacy)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="local simdutf repository with v9.1.0 and v9.2.0")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--compare-c-replay", type=Path, metavar="BEFORE",
                        help="time alternate deliveries with a binary that reruns every old C example")
    parser.add_argument("--cxx", default="clang++")
    parser.add_argument("--prepare-archives", type=Path, metavar="DIRECTORY",
                        help="rebuild and install the two content-addressed archives instead of running comparisons")
    args = parser.parse_args()
    versions = (LEGACY_VERSION, DETAILS_VERSION)
    if args.prepare_archives is not None:
        authorized = args.prepare_archives.resolve()
        authorized.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="mizume-simdutf-build-") as directory:
            records = {}
            for version in versions:
                source = Path(directory).resolve() / version
                build_library(args.repository.resolve(), source, args.cxx, version)
                records[version] = {"commit":VERSIONS[version][0], "sha256":prepare_archive(
                    args.cxx, source, authorized, version == DETAILS_VERSION)}
        print(json.dumps({"archives":records,"cxx":run(args.cxx,"--version").decode().splitlines()[0],
                          "cmake":run("cmake","--version").decode().splitlines()[0],
                          "sdk":run("xcrun","--show-sdk-version").decode().strip(),
                          "libtool":run("libtool","-V").decode().strip()}, indent=2, sort_keys=True))
        return
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-simdutf-link-") as directory:
        root = Path(directory).resolve()
        probes = {version:build_probe(args.repository.resolve(), root / version, args.cxx, version) for version in versions}
        older, _ = read_observations(probes[LEGACY_VERSION])
        newer, _ = read_observations(probes[DETAILS_VERSION])
        fixtures = utf16_inputs(probes[DETAILS_VERSION])
        legacy, details = older["utf16"], newer["utf16"]
        if legacy.keys() != details.keys() or any(row != details[key][:2] for key, row in legacy.items()):
            raise ValueError("the releases disagree about a legacy observable")

        graph = root / "simdutf.spg.json"
        initial = GraphEdits()
        public, _ = declare_route(initial, "convert_prefix", "mizume_simdutf_legacy")
        initial.node("module", name="codec", functions=[public], exports=[public])
        initial.commit(binary, graph)
        baseline = root / "legacy.spg.json"
        baseline.write_bytes(graph.read_bytes())
        object_file = root / "legacy.o"
        request(binary, graph, "build", artifact="object", output=object_file.name)
        legacy_imports = root / "legacy-imports.h"
        request(binary, graph, "build", artifact="c_import_header", output=legacy_imports.name)
        same_object = sha256(object_file.read_bytes()).hexdigest()
        outcomes = {}
        for version in versions:
            library = root / f"legacy-{version}.dylib"
            outcomes[version] = link(args.cxx, root / version, object_file, library, False, legacy_imports)
            outcomes[version]["legacy_client"] = check_legacy_c_facade(library, fixtures, legacy, details)
        if sha256(object_file.read_bytes()).hexdigest() != same_object or graph.read_bytes() != baseline.read_bytes():
            raise ValueError("the legacy object and its SPG should be unchanged across linking")

        snapshot = json.loads(graph.read_bytes())
        edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
        extended, _ = declare_route(edits, "convert_details", "mizume_simdutf_details", extra_output=True)
        module, = [int(k) for k,n in snapshot["nodes"].items() if n["kind"] == "module"]
        edits.requests.append(dict(op="replace",id=module,node=dict(kind="module",name="codec",
                                   functions=[public,extended],exports=[public,extended])))
        request(binary, graph, "apply", revision=snapshot["revision"], edits=edits.requests[1:])
        report = request(binary, graph, "review", base=baseline.name, section="prior_c_abi")
        if report["items"] or report["prior_c_abi"]["preserved"] != 1:
            raise ValueError("adding an API should preserve the old declaration")
        upgraded = root / "detailed.o"
        request(binary, graph, "build", artifact="object", output=upgraded.name)
        detail_imports = root / "detailed-imports.h"
        request(binary, graph, "build", artifact="c_import_header", output=detail_imports.name)
        linked = root / "with-details.dylib"
        link(args.cxx, root / DETAILS_VERSION, upgraded, linked, True, detail_imports)
        extra = {"declared_c_abi":report["prior_c_abi"],"legacy_client":check_legacy_c_facade(linked, fixtures, legacy, details),
                 "detailed_client":check_details(linked, details, fixtures)}
        pinned = verify_pinned(binary,root,args.cxx,fixtures,legacy,details,
                               {LEGACY_VERSION:legacy_imports,DETAILS_VERSION:detail_imports},
                               None if args.compare_c_replay is None else args.compare_c_replay.resolve())
        headers = {name:sha256(header.read_bytes()).hexdigest()
                   for name,header in (("legacy",legacy_imports),("detailed",detail_imports))}

    print(json.dumps({"mizume_sha256":sha256(binary.read_bytes()).hexdigest(),
                      "one_legacy_object_sha256":same_object,"legacy_links":outcomes,"with_details":extra,
                      "pinned_kernel_verification":pinned,
                      "generated_c_import_headers":headers,
                      "cxx":run(args.cxx,"--version").decode().splitlines()[0]},indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
