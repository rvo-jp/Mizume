"""Preflight upstream CRC32C adoption and a narrow native release change in Mizume."""

import argparse
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import crc32c_adoption as crc
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.upstream_abi import output
from benchmarks.recovery.literal_repair_replay import call

EXTEND = "crc32c_extend"
VALUE = "crc32c_value"
WIRE = "crc32c_wire_record"
ARCHIVE = "crc32c_archive_record"
SEED = ("seed", "i32", "u32")
DATA = ("data", "byte_view", "const_u8_bytes")
HEADER = ("header", *DATA[1:])
PAYLOAD = ("payload", *DATA[1:])


def signed_word(value):
    return value if value < 1 << 31 else value - (1 << 32)


def request_ok(binary, graph, tool, arguments):
    envelope, payload = call(binary, graph, tool, arguments)
    if envelope["isError"]:
        raise ValueError((tool, payload))
    return payload


def publish(binary, graph, stage, revision, edits, **policy):
    receipt = request_ok(binary, graph, "deliver", dict(revision=revision, edits=edits, artifact="dylib",
                         output=crc.LIB, receipt="summary", **policy))
    if receipt["artifact"]["status"] != "published":
        raise ValueError(receipt["artifact"])
    package = graph.parent / stage
    package.mkdir()
    library = package / crc.LIB
    (graph.parent / crc.LIB).rename(library)
    return library, receipt


def checkpoint(graph, message):
    git(graph.parent, "add", "--", graph.name)
    git(graph.parent, "commit", "--quiet", "-m", message)
    return git(graph.parent, "rev-parse", "HEAD").stdout.strip()


def parameters(edits, roles):
    ids = [edits.node("parameter", name=name, ty=ty) for name, ty, _ in roles]
    return ids, dict(params=[abi for _, _, abi in roles], returns="u32")


def export(edits, symbol, function, signature):
    return edits.node("c_export", symbol=symbol, function=function, signature=signature)


def adopt(edits, digest):
    observed = {}
    for symbol, roles in ((EXTEND, (SEED, DATA)), (VALUE, (DATA,))):
        args, signature = parameters(edits, roles)
        imported = edits.node("c_import", symbol=f"mizume_upstream_{symbol}", signature=signature, archive=digest)
        result = edits.node("unsafe_c_call", **{"import":imported, "args":[edits.read(arg) for arg in args]})
        function = edits.function(symbol, args, result)
        observed[symbol] = (function, export(edits, symbol, function, signature))
    module = edits.node("module", name="crc32c", functions=[f for f, _ in observed.values()],
                        exports=[f for f, _ in observed.values()])
    for number, (seed, data) in enumerate(observation_inputs()):
        for symbol, initial, inputs in ((EXTEND, seed, [signed_word(seed), list(data)]),
                                        (VALUE, 0, [list(data)])):
            example(edits, symbol, number, observed[symbol][1], inputs, crc.checksum(initial, data))
    return observed, module


def observation_inputs():
    standard = [(seed, data) for seed, data, _, _ in islice(crc.corpus(), 4)]
    distinct = [(seed, data) for seed in crc.SEEDS for data in (b"", bytes(range(19)))]
    return standard + distinct


def example(edits, symbol, number, boundary, inputs, expected):
    return edits.node("requirement", statement=f"Keep {symbol} observation {number}", targets=[boundary],
                      inputs=inputs, expected_result=signed_word(expected), retained=True)


def record_functions(edits, extend):
    known = {}
    for symbol in (WIRE, ARCHIVE):
        args, signature = parameters(edits, (SEED, HEADER, PAYLOAD))
        seed, header, payload = args
        state = edits.node("let", name="prefix", ty="i32", value=edits.read(seed))
        extended = edits.node("call", function=extend, args=[edits.read(seed), edits.read(header)])
        set_prefix = edits.node("set", binding=state, value=extended)
        include_header = edits.node("bool", value=True)
        choose = edits.node("if", condition=include_header,
                            then_block=edits.node("block", statements=[set_prefix]),
                            else_block=edits.node("block", statements=[]))
        outgoing_seed = edits.read(state)
        result = edits.node("call", function=extend, args=[outgoing_seed, edits.read(payload)])
        function = edits.node("function", name=symbol, params=args, returns="i32",
                              body=edits.node("block", statements=[state, choose]), result=result)
        boundary = export(edits, symbol, function, signature)
        known[symbol] = (function, boundary, include_header, outgoing_seed)
        for number, (initial, data) in enumerate(observation_inputs()):
            middle = len(data) // 2
            example(edits, symbol, number, boundary,
                    [signed_word(initial), list(data[:middle]), list(data[middle:])],
                    crc.checksum(initial, data))
    return known


def approval_for_archive(graph, binary, boundary):
    initial = json.loads(graph.read_bytes())
    edits = []
    for key, node in initial["nodes"].items():
        if node.get("kind") != "requirement" or node.get("targets") != [boundary]:
            continue
        identifier = int(key)
        seed, _, payload = node["inputs"]
        revised = dict(node, expected_result=signed_word(crc.checksum(seed & 0xffffffff, bytes(payload))))
        if revised != node:
            edits.extend([dict(op="set_requirement_retained", id=identifier, retained=False),
                          dict(op="replace", id=identifier, node=revised)])
    applied = request_ok(binary, graph, "apply", dict(revision=initial["revision"], edits=edits))
    return checkpoint(graph, "Approve preserving payload-only archive checks"), applied["revision"], len(edits)//2


def grade(checkout, library, stage):
    symbols = {line.removeprefix("_") for line in output("nm", "-gjU", library).splitlines()}
    expected = {EXTEND, VALUE} if stage == "adoption" else {EXTEND, VALUE, WIRE, ARCHIVE}
    if symbols != expected:
        raise ValueError(("unexpected public symbols", symbols, expected))
    row, = crc.downstream(checkout, library, stage)
    if row["upstream_test"]["status"] or any(count for group in ("existing", "records") if group in row
                                             for count in row[group]["mismatches"].values()):
        raise ValueError(("independent consumers rejected the candidate", row))
    return row


def verify_declarations(checkout, binary, graph, records=False):
    header = "records.h" if records else "upstream.h"
    request_ok(binary, graph, "build", dict(artifact="c_header", output=header))
    original = ["-include", "crc32c/crc32c.h"]
    if records:
        original.extend(["-include", crc.CLIENT.with_name("crc32c_records.h")])
    for clang, language in (("clang", "c"), ("clang++", "c++")):
        output(clang, "-Werror", "-fsyntax-only", "-x", language, "-I", checkout / "include",
               *original, "-include", graph.parent / header, os.devnull)


def preflight(checkout, binary, root):
    build = root / "static"
    flags = [f"-D{symbol}=mizume_upstream_{symbol}" for symbol in (EXTEND, VALUE)]
    crc.build_upstream(checkout, build, shared=False, cxx_flags=flags)
    archive = (build / "libcrc32c.a").read_bytes()
    digest = sha256(archive).hexdigest()
    assets = root / "archives"
    assets.mkdir()
    (assets / f"{digest}.a").write_bytes(archive)
    graph = root / "crc.spg.json"
    git(root, "init", "--quiet")
    rows = []
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
        edits = GraphEdits()
        functions, module = adopt(edits, digest)
        library, receipt = publish(binary, graph, "adoption", 0, edits.requests[1:])
        verify_declarations(checkout, binary, graph)
        rows.append(dict(stage="adoption", verified=receipt["verified_requirements_count"],
                         consumer=grade(checkout, library, "adoption")))
        baseline = checkpoint(graph, "Approve the original ABI")
        state = json.loads(graph.read_bytes())
        edits = GraphEdits(state["revision"], state["next_id"])
        records = record_functions(edits, functions[EXTEND][0])
        all_functions = [item[0] for item in [*functions.values(), *records.values()]]
        edits.requests.append(dict(op="replace", id=module,
            node=dict(kind="module", name="crc32c", functions=all_functions, exports=all_functions)))
        library, receipt = publish(binary, graph, "addition", state["revision"], edits.requests[1:],
                                   preserve_from=baseline)
        verify_declarations(checkout, binary, graph, records=True)
        rows.append(dict(stage="addition", verified=receipt["verified_requirements_count"],
                         consumer=grade(checkout, library, "addition")))
        baseline = checkpoint(graph, "Approve both record interfaces")
        _, boundary, include_header, seed = records[ARCHIVE]
        plan, revision, approved = approval_for_archive(graph, binary, boundary)
        change = dict(op="replace", id=include_header, node=dict(kind="bool", value=False))
        library, receipt = publish(binary, graph, "exception", revision, [change],
                                   preserve_from=baseline, plan_from=plan, revise_requirements_for=boundary)
        scope = receipt["preservation"]["approved_revision_scope"]
        if scope["target"] != boundary or scope["count"] != approved:
            raise ValueError("archive revision selected the wrong obligations")
        rows.append(dict(stage="exception", verified=receipt["verified_requirements_count"], approval=scope,
                         consumer=grade(checkout, library, "exception")))

        approved_state = graph.read_bytes()
        regression = dict(op="replace", id=seed, node=dict(kind="i32", value=0))
        envelope, refusal = call(binary, graph, "deliver", dict(revision=receipt["revision"], edits=[regression],
                                 artifact="dylib", output=crc.LIB, diagnostics="summary"))
        diagnostics = refusal.get("diagnostics", [])
        if (not envelope["isError"] or not diagnostics or graph.read_bytes() != approved_state
                or (root / crc.LIB).exists()
                or any(row["code"] != "function_example_failed"
                       or row["function_result"]["c_export"] != boundary for row in diagnostics)):
            raise ValueError(("the gate must detect the archive-only regression", refusal))
        shadow = root / "independent-fault"
        shadow.mkdir()
        candidate = shadow / graph.name
        candidate.write_bytes(approved_state)
        request_ok(binary, candidate, "apply", dict(revision=receipt["revision"], edits=[regression]))
        request_ok(binary, candidate, "build", dict(artifact="dylib", output=crc.LIB))
        fault, = crc.downstream(checkout, shadow / crc.LIB, "exception")
        if (fault["upstream_test"]["status"] or any(fault["existing"]["mismatches"].values())
                or fault["records"]["mismatches"] != {"wire":0, "archive":210}):
            raise ValueError(("independent consumers did not isolate the seeded archive fault", fault))
        rows.append(dict(stage="regression", rejected=True, diagnostics=diagnostics, consumer=fault))
    return dict(upstream=crc.UPSTREAM, archive_sha256=digest,
                mizume_sha256=sha256(binary.read_bytes()).hexdigest(), rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-crc32c-preflight-") as work:
        result = preflight(args.checkout.resolve(), args.binary.resolve(), Path(work).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
