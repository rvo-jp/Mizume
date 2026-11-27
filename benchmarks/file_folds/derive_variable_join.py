"""Try to derive a join when every input byte can change the state multiplier."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from platform import machine, system
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.crc32c_table_proof import low_byte, ok
from benchmarks.file_folds.derive_segment_join import verify_candidate
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_process import measured


MASK = 0xffffffff
INITIAL = 135792468
CAPACITY = 1024 * 1024
FIXED = 257
MODE_CHANGE = 16
HIDDEN_STATE = 0x71234567
HIDDEN_BYTE = 173


def step(edit, *, delta, nonlinear):
    state, byte = edit.parameters(("state", "byte"))
    change = edit.integer(delta)
    high = edit.binary("logical_shift_right", edit.read(byte), edit.integer(7))
    adjusted = edit.binary("multiply", high, change)
    factor = edit.binary("add", edit.integer(FIXED), adjusted)
    carried = edit.binary("multiply", edit.read(state), factor)
    salted = edit.binary("add", edit.binary("multiply", edit.read(byte), edit.integer(17)), edit.integer(11))
    update = edit.node("let", name="next", ty="i32", value=edit.binary("add", carried, salted))
    body = [update]
    if nonlinear:
        equals_state = edit.binary("equal", edit.read(state), edit.integer(HIDDEN_STATE))
        equals_byte = edit.binary("equal", edit.read(byte), edit.integer(HIDDEN_BYTE))
        condition = edit.binary("and", equals_state, equals_byte)
        changed = edit.binary("bit_xor", edit.read(update), edit.integer(1))
        setter = edit.node("set", binding=update, value=changed)
        body.append(edit.node("if", condition=condition, then_block=edit.node("block", statements=[setter]),
                              else_block=edit.node("block", statements=[])))
    fn = edit.node("function", name="step", params=[state, byte], returns="i32",
                   body=edit.node("block", statements=body), result=edit.read(update))
    return fn, change


def seed(binary, graph, *, delta=0, nonlinear=False, initial=INITIAL):
    edit = GraphEdits()
    source, change = step(edit, delta=delta, nonlinear=nonlinear)
    state, byte = edit.parameters(("state", "byte"))
    anchor = edit.node("call", function=source, args=[edit.read(state), low_byte(edit, edit.read(byte))])
    baseline = edit.function("fingerprint_step", [state, byte], anchor)
    path, output = [edit.node("parameter", name=name, ty="path") for name in ("input", "output")]
    state, byte = edit.parameters(("state", "byte"))
    update = edit.node("call", function=baseline, args=[edit.read(state), edit.read(byte)])
    fold = edit.node("fold_file", path=edit.read(path), initial=edit.integer(initial), state=state, byte=byte,
                     update=update, max_buffer_bytes=CAPACITY)
    buffer = edit.node("byte_buffer", name="result")
    append = edit.node("append_i32", buffer=buffer, value=fold)
    save = edit.node("save_bytes", buffer=buffer, path=edit.read(output))
    entry = edit.node("function", name="fingerprint", params=[path, output], returns="i32",
                      body=edit.node("block", statements=[buffer, append, save]), result=edit.integer(0))
    edit.node("module", name="fingerprint", functions=[source, baseline, entry], exports=[baseline, entry])
    edit.requests.append(dict(op="set_entry", entry=entry))
    edit.node("requirement", statement="Retain the initial fingerprint for empty input", retained=True,
              targets=[entry], inputs=["input", "output"], exit_code=0,
              files=dict(setup=dict(input=""), expect=dict(output=str(initial))))
    grade = reference(initial & MASK, b"unchanged", delta, nonlinear=nonlinear)
    expected = grade if grade < 2**31 else grade - 2**32
    edit.node("requirement", statement="Keep the fingerprint of a low-range record", retained=True,
              targets=[entry], inputs=["input", "output"], exit_code=0,
              files=dict(setup=dict(input="unchanged"), expect=dict(output=str(expected))))
    edit.commit(binary, graph)
    return dict(step=source, baseline=baseline, anchor=anchor, delta=change, entry=entry, fold=fold)


def approve(graph):
    git(graph.parent, "add", graph.name)
    git(graph.parent, "commit", "--quiet", "-m", "Approve the sequential fingerprint")
    return git(graph.parent, "rev-parse", "HEAD").stdout.strip()


def affine_candidate(edit, source):
    state, byte = edit.parameters(("state", "byte"))
    at_zero = edit.node("call", function=source, args=[edit.integer(0), edit.read(byte)])
    offset = edit.node("let", name="at_zero", ty="i32", value=at_zero)
    at_one = edit.node("call", function=source, args=[edit.integer(1), edit.read(byte)])
    multiplier = edit.binary("subtract", at_one, edit.read(offset))
    result = edit.binary("add", edit.binary("multiply", edit.read(state), multiplier), edit.read(offset))
    return edit.node("function", name="derived", params=[state, byte], returns="i32",
                     body=edit.node("block", statements=[offset]), result=result)


def reference(state, data, delta, *, nonlinear=False):
    for byte in data:
        exceptional = nonlinear and state == HIDDEN_STATE and byte == HIDDEN_BYTE
        state = (state * (FIXED + (byte >> 7) * delta) + byte * 17 + 11) & MASK
        if exceptional:
            state ^= 1
    return state


def independent_joins(delta):
    rng = Random(8493604)
    pairs = ((b"", b""), (b"1234", b"56789"), (b"", b"earlier"), (b"later", b""))
    random = tuple((rng.randbytes(rng.randrange(4097)), rng.randbytes(rng.randrange(4097))) for _ in range(96))
    for left, right in (*pairs, *random):
        initial = rng.getrandbits(32)
        prefix = reference(initial, left, delta)
        zero = reference(0, right, delta)
        one = reference(1, right, delta)
        joined = (prefix * (one - zero) + zero) & MASK
        assert joined == reference(initial, left + right, delta)
    return len(pairs) + len(random)


def calibrate(binary, root):
    findings = {}
    for name, delta, nonlinear in (("fixed", 0, False), ("per_byte", MODE_CHANGE, False),
                                   ("nonlinear_control", MODE_CHANGE, True)):
        folder = root / name
        folder.mkdir()
        graph = folder / "fingerprint.spg.json"
        targets = seed(binary, graph, delta=delta, nonlinear=nonlinear)
        git(folder, "init", "--quiet")
        commit = approve(graph)
        result = verify_candidate(binary, graph, commit, targets["baseline"], targets["anchor"],
                                  lambda edit: affine_candidate(edit, targets["step"]))
        if result["proof"]["status"] == "equivalent":
            assert not nonlinear
            result["independent_joins"] = independent_joins(delta)
        elif result["proof"]["status"] == "different":
            assert nonlinear, result
            state, byte = result["proof"]["inputs"]
            octet = bytes([byte & 255])
            original = reference(state & MASK, octet, delta, nonlinear=nonlinear)
            normal = reference(state & MASK, octet, delta)
            assert (result["proof"]["baseline_result"] & MASK) == original
            assert (result["proof"]["candidate_result"] & MASK) == normal
        findings[name] = result
    return findings


def publish(binary, graph, baseline, name, lanes, *, revision, edits=(), proof_field="affine_folds",
            expected_parallel=None):
    policy = graph.with_name("release.json")
    policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=baseline,
                                      fold_parallel_lanes=lanes)), encoding="utf-8")
    request = dict(revision=revision, output=name, edits=list(edits))
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        preflight = ok(binary, graph, "deliver", dict(request, dry_run=True))
        result = ok(binary, graph, "deliver",
                    dict(request, expected_preflight_sha256=preflight["preflight_sha256"]))
    assert preflight["artifact"]["sha256"] == result["artifact"]["sha256"]
    assert preflight["fold_parallel"] == result["fold_parallel"]
    if expected_parallel is None:
        expected_parallel = lanes > 1
    assert result["fold_parallel"].get(proof_field, 0) == int(expected_parallel), result
    return dict(artifact_sha256=result["artifact"]["sha256"], profile=result["fold_parallel"],
                preflight_sha256=preflight["preflight_sha256"],
                verified_requirements=result["verified_requirements"])


def kernel_study(binary, root, repetitions):
    graph = root / "fingerprint.spg.json"
    targets = seed(binary, graph)
    git(root, "init", "--quiet")
    baseline = approve(graph)
    original = graph.read_bytes()
    original_node = json.loads(original)["nodes"][str(targets["delta"])]
    variable = dict(op="replace", id=targets["delta"], node=dict(original_node, value=MODE_CHANGE))
    history = {
        name: publish(binary, graph, baseline, name, lanes, revision=1)
        for name, lanes in (("fixed_serial", 1), ("fixed_parallel", 4))
    }
    assert graph.read_bytes() == original
    history["variable_parallel"] = publish(binary, graph, baseline, "variable_parallel", 4,
                                           revision=1, edits=[variable])
    revised = graph.read_bytes()
    history["variable_serial"] = publish(binary, graph, baseline, "variable_serial", 1, revision=2)
    assert graph.read_bytes() == revised
    old, new = json.loads(original), json.loads(revised)
    assert new["revision"] == old["revision"] + 1
    assert new["nodes"] == old["nodes"] | {str(targets["delta"]):variable["node"]}
    inputs = root / "input"
    output = root / "output"
    data = Random(307294).randbytes(8 * CAPACITY)
    cases = {
        "empty": b"", "low": b"unchanged", "mixture": bytes([0, 127, 128, 255, 31]),
        "before_parallel": data[:CAPACITY // 2 - 1], "parallel_boundary": data[:CAPACITY // 2 + 1],
        "second_buffer": data[:CAPACITY + 13], "large": data,
    }
    results = {}
    observations = {name: [] for name in history}
    for name, payload in cases.items():
        inputs.write_bytes(payload)
        expected = {phase:reference(INITIAL, payload, delta) for phase, delta in (("fixed", 0), ("variable", MODE_CHANGE))}
        results[name] = expected
        for variant in history:
            status, _ = measured([root / variant, inputs, output])
            assert status == 0 and int(output.read_text()) & MASK == expected[variant.split("_")[0]]
    assert results["large"]["fixed"] != results["large"]["variable"]
    for index in range(repetitions):
        names = tuple(observations)
        rotation = index % len(names)
        for variant in names[rotation:] + names[:rotation]:
            status, usage = measured([root / variant, inputs, output])
            expected = results["large"][variant.split("_")[0]]
            assert status == 0 and int(output.read_text()) & MASK == expected
            observations[variant].append(usage)
    return dict(platform=system(), machine=machine(), versions=dict(
                    fixed=sha256(original).hexdigest(), variable=sha256(revised).hexdigest(), edited_node=targets["delta"]),
                publication=history, expected_fingerprints=results, buffer_bytes=CAPACITY,
                measured_bytes=len(data), medians_ms={name:median(row["wall_ns"] for row in values) / 1e6
                                                      for name, values in observations.items()},
                observations=observations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--kernel", action="store_true", help="publish both profiles before and after a one-node revision")
    parser.add_argument("--repetitions", type=int, default=8)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-affine-join-") as directory:
        root, binary = Path(directory).resolve(), args.binary.resolve()
        result = kernel_study(binary, root, args.repetitions) if args.kernel else calibrate(binary, root)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
