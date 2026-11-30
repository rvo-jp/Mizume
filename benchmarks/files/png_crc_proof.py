"""Try the Kernel's existing equivalence policy on a CRC update and a wrong table."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.support import GraphEdits, call, git


IEEE = 0xEDB88320
CASTAGNOLI = 0x82F63B78


def signed(value):
    if value >= 1 << 31:
        return value - (1 << 32)
    return value


def table(polynomial):
    entries = []
    for octet in range(256):
        state = octet
        for _ in range(8):
            state = (state >> 1) ^ (polynomial if state & 1 else 0)
        entries.append(signed(state))
    return entries


def low_bits(edits, value, width):
    high = edits.binary("logical_shift_right", value(), edits.integer(width))
    before = edits.binary("multiply", high, edits.integer(1 << width))
    return edits.binary("subtract", value(), before)


def scalar_graph(compiler, graph):
    edits = GraphEdits()
    seed, octet = edits.parameters(["seed", "octet"])
    first_body_id = edits.next_id
    initial = edits.binary("bit_xor", edits.read(seed), low_bits(edits, lambda: edits.read(octet), 8))
    previous = edits.node("let", name="input_word", ty="i32", value=initial)
    body = [previous]
    for index in range(8):
        low = low_bits(edits, lambda: edits.read(previous), 1)
        set_bit = edits.binary("equal", low, edits.integer(1))
        polynomial = edits.node("if_value", returns="i32", condition=set_bit,
                                when_true=edits.integer(signed(IEEE)), when_false=edits.integer(0))
        down = edits.binary("logical_shift_right", edits.read(previous), edits.integer(1))
        next_word = edits.binary("bit_xor", down, polynomial)
        previous = edits.node("let", name=f"bit_{index}", ty="i32", value=next_word)
        body.append(previous)
    expression = edits.read(previous)
    block = edits.node("block", statements=body)
    function = edits.node("function", name="crc32_change", params=[seed, octet],
                          returns="i32", body=block, result=expression)
    edits.node("module", name="crc", functions=[function], exports=[function])
    edits.commit(compiler, graph)
    return seed, octet, function, range(first_body_id, function), edits.next_id


def compare(compiler, graph):
    seed, octet, function, old_body, next_id = scalar_graph(compiler, graph)
    directory = graph.parent
    git(directory, "init", "--quiet")
    git(directory, "add", graph.name)
    git(directory, "commit", "--quiet", "-m", "Approve the bit-by-bit IEEE transition")
    reference = git(directory, "rev-parse", "HEAD").stdout.strip()

    candidate = GraphEdits(revision=1, next_id=next_id)
    table_index = low_bits(candidate, lambda: candidate.binary(
        "bit_xor", candidate.read(seed), candidate.read(octet)), 8)
    values = table(IEEE)
    lookup = candidate.node("i32_table", index=table_index, values=values, default=0)
    shifted = candidate.binary("logical_shift_right", candidate.read(seed), candidate.integer(8))
    result = candidate.binary("bit_xor", shifted, lookup)
    body = candidate.node("block", statements=[])
    expected_proof = candidate.node("requirement", statement="Preserve every IEEE CRC change",
                                     targets=[function], retained=True, preserve_result_from=reference)
    plan = candidate.requests[1:] + [
        dict(op="replace", id=function, node=dict(kind="function", name="crc32_change",
             params=[seed, octet], returns="i32", body=body, result=result)),
        *[dict(op="remove", id=node) for node in old_body],
    ]
    started = monotonic()
    reply, approved = call(compiler, graph, "apply", dict(revision=1, edits=plan, verify=True))
    seconds = monotonic() - started
    if reply["isError"]:
        return dict(equivalent=False, outcome=approved, seconds=seconds)
    assert approved["verified_result_equivalence"] == [expected_proof], approved
    accepted = graph.read_bytes()
    failures = {}
    mutation = list(values)
    mutation[255] ^= 1
    for name, changed in (("castagnoli", table(CASTAGNOLI)), ("last_entry", mutation)):
        alteration = dict(kind="i32_table", index=table_index, values=changed, default=0)
        reply, refusal = call(compiler, graph, "apply", dict(revision=2, verify=True,
            edits=[dict(op="replace", id=lookup, node=alteration)]))
        assert reply["isError"] and graph.read_bytes() == accepted, refusal
        issue, = refusal["diagnostics"]
        assert issue["code"] == "result_equivalence_failed", issue
        failures[name] = issue["result_equivalence"]
    return dict(equivalent=True, seconds=seconds, proof_id=expected_proof,
                accepted_snapshot_sha256=sha256(accepted).hexdigest(), rejected=failures)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-crc-proof-") as temporary:
        result = compare(args.binary.resolve(strict=True), Path(temporary).resolve() / "crc.spg.json")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
