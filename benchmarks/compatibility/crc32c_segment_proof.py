"""Protect the order of separately supplied CRC32C buffers at a C release boundary."""

from argparse import ArgumentParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility import crc32c_adoption as crc
from benchmarks.compatibility import crc32c_mizume as native
from benchmarks.compatibility.crc32c_table_proof import bitwise_step, c_entry, lookup_step, ok
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.recovery.literal_repair_replay import call


def compose(edits, name, extend):
    [seed] = edits.parameters(["seed"])
    header = edits.node("parameter", name="header", ty="byte_view")
    payload = edits.node("parameter", name="payload", ty="byte_view")
    base, first, second = [edits.read(arg) for arg in (seed, header, payload)]
    prefix = edits.node("call", function=extend, args=[base, first])
    result = edits.node("call", function=extend, args=[prefix, second])
    function = edits.function(name, [seed, header, payload], result)
    boundary = c_entry(edits, function, name, ["u32", "const_u8_bytes", "const_u8_bytes"])
    return function, boundary, prefix, (seed, header, payload), (base, first, second)


def setup(binary, graph):
    e = GraphEdits()
    bitwise = bitwise_step(e)
    lookup, _, _ = lookup_step(e)
    extend, change_call, prior_call, _ = e.byte_fold(native.EXTEND, bitwise)
    data = e.node("parameter", name="data", ty="byte_view")
    value = e.function(native.VALUE, [data], e.node("call", function=extend, args=[e.integer(0), e.read(data)]))
    c_extend = c_entry(e, extend, native.EXTEND, ["u32", "const_u8_bytes"])
    c_entry(e, value, native.VALUE, ["const_u8_bytes"])
    wire = compose(e, native.WIRE, extend)
    archive = compose(e, native.ARCHIVE, extend)
    public = [extend, value, wire[0], archive[0]]
    e.node("module", name="crc32c", functions=[bitwise, lookup, *public], exports=public)
    for number, (seed, data) in enumerate(((0, b""), (1, b"test"), (0x80000000, b"\xff"))):
        native.example(e, native.EXTEND, number, c_extend, [native.signed_word(seed), list(data)],
                       crc.checksum(seed, data))
        # Identical halves would allow a swap; an empty prefix would allow an omission.
        for header, payload, symbol, details in ((data, data, native.WIRE, wire),
                                                 (b"", data, native.ARCHIVE, archive)):
            native.example(e, symbol, number, details[1], [native.signed_word(seed), list(header), list(payload)],
                           crc.checksum(seed, header + payload))
    e.commit(binary, graph)
    git(graph.parent, "init", "--quiet")
    baseline = native.checkpoint(graph, "Approve the two ordered walks")
    return baseline, wire, archive, dict(op="replace", id=change_call, node=dict(prior_call, function=lookup))


def replay_failure(binary, graph, target, revision, proof, changes, altered):
    before = graph.read_bytes()
    refused_output = "refused.dylib"
    reply, result = call(binary, graph, "deliver", dict(revision=revision, edits=changes,
                          artifact="dylib", output=refused_output))
    [diagnostic] = result["diagnostics"]
    witness = diagnostic.get("result_equivalence", {})
    if (not reply["isError"] or diagnostic["code"] != "result_equivalence_failed"
            or witness["function"] != target or witness["requirement"] != proof
            or graph.read_bytes() != before or (graph.parent / refused_output).exists()):
        raise ValueError(("changed sequence was not rejected with a witness", result))
    seed, header, payload = witness["inputs"]
    buffers = bytes(header), bytes(payload)
    original = crc.checksum(seed & 0xffffffff, b"".join(buffers))
    changed = crc.checksum(seed & 0xffffffff, altered(*buffers))
    if (original == changed or witness["baseline_result"] & 0xffffffff != original
            or witness["candidate_result"] & 0xffffffff != changed):
        raise ValueError(("the independent calculation did not reproduce the witness", witness))
    ok(binary, graph, "apply", dict(revision=revision, edits=changes))
    verified = ok(binary, graph, "verify", dict(summary=True))
    if verified["failed"] != 0 or verified["native_checks"] != 9:
        raise ValueError(("the stored examples detected a deliberately missed fault", verified))
    graph.write_bytes(before)
    return witness


def experiment(binary, checkout, root):
    graph = root / "crc.spg.json"
    baseline, wire, archive, update = setup(binary, graph)
    current = json.loads(graph.read_bytes())
    nodes = current["nodes"]
    original = nodes[str(wire[0])]
    result = original["result"]
    factor = GraphEdits(revision=1, next_id=current["next_id"])
    partial = factor.node("let", name="computed_prefix", ty="i32", value=wire[2])
    use_partial = factor.read(partial)
    factor.requests.extend([
        dict(op="replace", id=original["body"], node=dict(kind="block", statements=[partial])),
        dict(op="replace", id=result, node=dict(nodes[str(result)], args=[use_partial, wire[4][2]])),
    ])
    subjects = [wire[0], archive[0]]
    conditions = [
        dict(op="insert", node=dict(kind="requirement", statement="Preserve ordered CRC32C over both views",
                                   targets=[target], retained=True, preserve_result_from=baseline))
        for target in subjects
    ]
    started = monotonic()
    lib, receipt = native.publish(binary, graph, "table", 1, [update, *factor.requests[1:], *conditions],
                                  preserve_from=baseline)
    elapsed = monotonic() - started
    if receipt["verified_result_equivalence_count"] != 2 or receipt["verified_requirements_count"] != 9:
        raise ValueError(("expected whole-input proofs and saved examples", receipt))
    observation = native.grade(checkout, lib, "addition")

    _, header, payload = wire[3]
    _, first, second = wire[4]
    swap = [dict(op="replace", id=first, node=dict(kind="read", binding=payload)),
            dict(op="replace", id=second, node=dict(kind="read", binding=header))]
    expected = factor.next_id
    swapped = replay_failure(binary, graph, wire[0], receipt["revision"], expected, swap,
                             lambda first_view, second_view: second_view + first_view)

    seed, _, _ = archive[3]
    base, first, _ = archive[4]
    drop = [dict(op="replace", id=archive[2], node=dict(kind="read", binding=seed)),
            dict(op="remove", id=base),
            dict(op="remove", id=first)]
    dropped = replay_failure(binary, graph, archive[0], receipt["revision"], expected + 1, drop,
                             lambda _, second_view: second_view)
    return dict(upstream=crc.UPSTREAM, binary_sha256=crc.sha(binary.read_bytes()), release_seconds=round(elapsed, 6),
                whole_input_proofs=receipt["verified_result_equivalence_count"],
                stored_native_examples=receipt["verified_requirements_count"],
                independent_observations=dict(observation, existing_count=852, added_count=568),
                swap=swapped, omit_header=dropped)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--checkout", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-crc32c-segments-") as folder:
        result = experiment(args.binary.resolve(), args.checkout.resolve(), Path(folder).resolve())
        print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
