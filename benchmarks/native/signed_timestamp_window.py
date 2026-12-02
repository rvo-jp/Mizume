"""Compare an i64 timestamp boundary with an order-preserving size adapter."""
from argparse import ArgumentParser
from ctypes import CDLL, c_int32, c_int64, c_size_t
from hashlib import file_digest, sha256
import json
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call, commit, git
from tools.build_application import ROOT, prepare_component, publish

MINIMUM, MAXIMUM = -(1 << 63), (1 << 63) - 1
WINDOW = -189388800000, 31536000001


def classify(value, start, end):
    if start >= end:
        return -1
    if value < start:
        return 0
    return 1 if value < end else 2


def biased(value):
    return value - MINIMUM


def build(compiler, work, *, signed):
    work.mkdir()
    ty = "i64" if signed else "size"
    less_than = "i64_less_than" if signed else "size_less_than"
    convert = (lambda value: {"i64": str(value)}) if signed else (lambda value: {"size": str(biased(value))})
    edits = GraphEdits()
    value, start, end = [edits.node("parameter", name=name, ty=ty)
                         for name in ("timestamp", "start", "end")]

    def less(left, right):
        return edits.binary(less_than, edits.read(left), edits.read(right))

    def select(test, yes, no):
        return edits.node("if_value", condition=test, when_true=yes, when_false=no, returns="i32")

    in_range = select(less(value, end), edits.integer(1), edits.integer(2))
    valid_window = select(less(value, start), edits.integer(0), in_range)
    result = select(less(start, end), valid_window, edits.integer(-1))
    symbol = "timestamp_window"
    function = edits.node("function", name=symbol, params=[value, start, end], returns="i32",
                          body=edits.node("block", statements=[]), result=result)
    exported = edits.node("c_export", function=function, symbol=symbol,
                          signature={"params": [ty] * 3, "returns": "i32"})
    edits.node("module", name="timestamps", functions=[function], exports=[function])
    examples = [
        (MINIMUM, MINIMUM, MAXIMUM),
        (MAXIMUM, MINIMUM, MAXIMUM),
        (-(1 << 53) - 1, -(1 << 53), 1 << 53),
        ((1 << 53) + 1, 0, (1 << 53) + 1),
        (0, 1, -1),
    ]
    for item in examples:
        edits.node("requirement", statement="Classify the timestamp in a half-open window.",
                   targets=[exported], retained=True, inputs=list(map(convert, item)),
                   expected_result=classify(*item))
    graph = work / "timestamps.spg.json"
    edits.commit(compiler, graph)
    native = library_name("timestamps")
    _, header = call(compiler, graph, "build", {"artifact": "c_header", "output": "timestamps.h"})
    assert not header.get("diagnostics") and (work / "timestamps.h").is_file(), header
    _, receipt = call(compiler, graph, "deliver", {"revision": 1, "edits": [], "artifact": "dylib", "output": native})
    assert receipt["artifact"]["status"] == "published", receipt
    assert len(receipt["verified_requirements"]) == len(examples), receipt
    c_type = "int64_t" if signed else "size_t"
    run(["clang", "-std=c17", "-Wall", "-Wextra", "-Werror", "-fsyntax-only", "-I", work,
         "-x", "c", "-"],
        input='#include "timestamps.h"\n'
              f'int32_t (*bound_check)({c_type}, {c_type}, {c_type}) = &timestamp_window;\n',
        text=True, check=True)

    library = CDLL(str(work / native))
    function = library.timestamp_window
    function.argtypes = [c_int64 if signed else c_size_t] * 3
    function.restype = c_int32
    encode = int if signed else biased
    return (
        lambda *args: function(*map(encode, args)),
        {"spg_sha256": sha256(graph.read_bytes()).hexdigest(), "artifact_sha256": receipt["artifact"]["sha256"],
         "retained": len(examples), "c_input": c_type},
    )


def verify_cli(binary, work, rows):
    source = work / "events"
    destination = work / "window"
    source.write_text("".join(f"{row['time']}\n" for row in rows))
    command = [binary, "--", source, destination]
    approved = "".join(f"{row['time']}\n" for row in rows if classify(row["time"], *WINDOW) == 1).encode()

    def invoke(bounds):
        return run([*command, *map(str, bounds)], timeout=20, capture_output=True)

    success = invoke(WINDOW)
    assert (success.returncode, success.stdout, success.stderr) == (0, b"", b""), success
    assert destination.read_bytes() == approved
    inode = destination.stat().st_ino
    for text in ("-0", "+1", "01", "-01", "1e3", "9223372036854775808", "-9223372036854775809"):
        source.write_text("0\n" + text + "\n")
        failure = invoke(WINDOW)
        assert failure.returncode == 65 and destination.read_bytes() == approved, failure
        assert destination.stat().st_ino == inode

    source.write_text("0\n")
    for bounds in (("9223372036854775808", 1), (-1, "-9223372036854775809"), (0, 0), (1, 0)):
        failure = invoke(bounds)
        assert failure.returncode == 64 and destination.read_bytes() == approved, failure
        assert destination.stat().st_ino == inode
    return {"rows": approved.count(b"\n"), "sha256": sha256(approved).hexdigest(),
            "late_bad_line_protects_existing_output": True, "bad_window_protects_existing_output": True}


def verify_order_proof(compiler, root):
    repository = root / "proof"
    repository.mkdir()
    graph = repository / "order.spg.json"
    git(repository, "init", "--quiet")

    def construct(destination, mode):
        edits = GraphEdits()
        arguments = [edits.node("parameter", name=name, ty="size") for name in ("left", "right")]
        result = edits.node("bool", value=False)
        body = edits.node("block", statements=[])
        function = edits.node("function", name="order", params=arguments, returns="bool", body=body, result=result)
        edits.node("module", name="order", functions=[function], exports=[function])
        operands = [edits.read(arg) for arg in arguments]
        operator = "size_less_than"
        if mode == "biased":
            operands = [edits.binary("size_add", item, edits.node("size", value=str(1 << 63)))
                        for item in operands]
        elif mode == "signed":
            operands = [edits.node("i64_from_bits", value=item) for item in operands]
            operator = "i64_less_than"
        edits.requests.append({"op": "replace", "id": result,
                               "node": {"kind": "binary", "op": operator,
                                        "left": operands[0], "right": operands[1]}})
        edits.commit(compiler, destination)
        return function

    target = construct(graph, "biased")
    approved = commit(repository, "Approve order of signed words using their biased positions")
    request = {"section": "equivalence", "target": target, "base_commit": approved}
    for mode, required in (("signed", "equivalent"), ("unsigned", "different")):
        proposed = root / f"{mode}-order.spg.json"
        construct(proposed, mode)
        copyfile(proposed, graph)
        _, result = call(compiler, graph, "review", request)
        observation = result["equivalence"]
        assert observation["status"] == required, observation
    inputs = [int(value["size"]) for value in observation["inputs"]]
    interprets_signed = [value - (1 << 64) if value >= 1 << 63 else value for value in inputs]
    assert observation["baseline_result"] == (interprets_signed[0] < interprets_signed[1])
    assert observation["candidate_result"] == (inputs[0] < inputs[1])
    assert (interprets_signed[0] < 0) != (interprets_signed[1] < 0)
    return {"signed_order_matches_biased_words": True,
            "unsigned_counterexample_as_signed": list(map(str, interprets_signed))}


def verify_cli_control(root, signed_compiler, control_compiler, rows, signed_report):
    source = ROOT / "apps" / "epoch-window" / "window.component.json"
    control = json.loads(source.read_text())
    nodes = control["nodes"]
    next_id = max(map(int, nodes)) + 1
    for node in list(nodes.values()):
        for field in ("ty", "payload", "returns"):
            if node.get(field) == "i64":
                node[field] = "size"
        if node.get("op") == "i64_less_than":
            node["op"] = "size_less_than"
        if node["kind"] == "i64_from_bits":
            raw = node["value"]
            nodes[str(next_id)] = {"kind": "size", "value": str(1 << 63)}
            node.clear()
            node.update(kind="binary", op="size_add", left=raw, right=next_id)
            next_id += 1
    folder = root / "epoch-window"
    folder.mkdir()
    component = folder / "window.component.json"
    component.write_text(json.dumps(control))
    issued = publish(control_compiler, component, root / "issued-control")
    report = verify_cli(Path(issued["executable"]), folder, rows)
    assert report == signed_report
    report["retained"] = issued["verified_requirements"]
    report["executable_sha256"] = issued["sha256"]

    for label, path, compiler in (("i64", source, signed_compiler), ("size", component, control_compiler)):
        altered = json.loads(path.read_text())
        program = altered["nodes"]
        entry = program[str(altered["entry"])]
        _, branch = program[str(entry["body"])]["statements"]
        comparison = program[str(program[str(branch)]["condition"])]
        # Change the lower timestamp in the entry to a byte budget at the same position.
        program[str(comparison["left"])] = {"kind": "size", "value": 16 * 1024 * 1024}
        target = root / f"mix-{label}"
        target.mkdir()
        changed = target / "changed.component.json"
        changed.write_text(json.dumps(altered))
        request = prepare_component(changed, target)
        del request["output"]
        reply, checked = call(compiler, target / "change.spg.json", "apply", request)
        mismatch = [item["mismatch"] for item in checked.get("diagnostics", [])
                    if item["code"] == "type_mismatch"]
        if label == "i64":
            assert reply["isError"] and {"expected": "i64", "actual": "size"} in mismatch, checked
        else:
            assert not reply["isError"] and checked["revision"] == 1, checked
        report[f"{label}_rejects_confused_quantity"] = bool(reply["isError"])
    return report


def verify(signed_compiler, control_compiler, input_path, cli_binary=None, prove=False):
    with input_path.open("rb") as data:
        digest = file_digest(data, "sha256").hexdigest()
    rows = [json.loads(line) for line in input_path.read_text().splitlines()]
    assert all(type(row["time"]) is int and MINIMUM <= row["time"] <= MAXIMUM for row in rows)
    check = {}
    with TemporaryDirectory(prefix="signed-timestamp-window-") as root:
        signed, check["i64"] = build(signed_compiler, Path(root) / "signed", signed=True)
        control, check["size"] = build(control_compiler, Path(root) / "control", signed=False)
        edges = [MINIMUM, MINIMUM + 1, -((1 << 53) + 1), -1, 0, 1, (1 << 53) + 1, MAXIMUM - 1, MAXIMUM]
        for value in edges:
            for start in edges:
                for end in edges:
                    assert signed(value, start, end) == control(value, start, end) == classify(value, start, end)

        expected = [row for row in rows if classify(row["time"], *WINDOW) == 1]
        actual = [row for row in rows if signed(row["time"], *WINDOW) == 1]
        alternate = [row for row in rows if control(row["time"], *WINDOW) == 1]
        assert actual == alternate == expected
        native_cli = verify_cli(cli_binary, Path(root), rows) if cli_binary else None
        control_cli = verify_cli_control(Path(root), signed_compiler, control_compiler, rows, native_cli) if cli_binary else None
        proof = verify_order_proof(signed_compiler, Path(root)) if prove else None
    return {"input_sha256": digest, "rows": len(rows), "selected": len(expected), "window": WINDOW,
            "selected_ids": [row["id"] for row in expected], "integer_boundary_cases": len(edges) ** 3,
            "approaches": check, "native_cli": native_cli, "control_cli": control_cli, "order_proof": proof}


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    for name in ("signed_compiler", "control_compiler", "input_path"):
        cli.add_argument(name, type=lambda value: Path(value).resolve())
    cli.add_argument("--cli-binary", type=lambda value: Path(value).resolve())
    cli.add_argument("--prove", action="store_true")
    print(json.dumps(verify(**vars(cli.parse_args())), indent=2))
