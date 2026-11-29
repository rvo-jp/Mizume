"""Check a single protected output across many independently selected writers."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.support import GraphEdits, call


def writer(edit, destination, index):
    value = edit.node("byte_buffer", name="content")
    emit = edit.node("append_i32", buffer=value, value=edit.integer(index))
    save = edit.node("save_bytes", buffer=value, path=edit.read(destination))
    body = edit.node("block", statements=[value, emit, save])
    return edit.node("function", name=f"part_{index}", params=[destination],
                     returns="i32", body=body, result=edit.integer(0))


def branch(edit, selector, destination, function, index):
    chosen = edit.binary("equal", edit.read(selector), edit.integer(index))
    invocation = edit.node("call", function=function, args=[edit.read(destination)])
    status = edit.node("let", name="called", ty="i32", value=invocation)
    return edit.node("if", condition=chosen,
                     then_block=edit.node("block", statements=[status]),
                     else_block=edit.node("block", statements=[]))


def build(binary, graph, writers):
    steps = GraphEdits()
    output, side = (steps.node("parameter", name=name, ty="path") for name in ("output", "side"))
    selector, supplied_status = steps.parameters(("selector", "status"))
    functions, paths = [], []
    for index in range(writers):
        destination = steps.node("parameter", name="destination", ty="path")
        functions.append(writer(steps, destination, index))
        paths.append(branch(steps, selector, output, functions[-1], index))
    body = steps.node("block", statements=paths)
    entry = steps.node("function", name="publish", params=[output, side, selector, supplied_status],
                       returns="i32", body=body, result=steps.read(supplied_status))
    steps.requests.append(dict(op="set_entry", entry=entry))
    steps.node("requirement", statement="Check the first normal invocation",
        retained=True, targets=[entry], inputs=["destination", "side", 0, 0],
        exit_code=0, files=dict(setup={"destination": "keep"}, expect={"destination": "0"}))
    module = steps.node("module", name="file_work", functions=[*functions, entry], exports=[entry])
    steps.commit(binary, graph)
    return entry, output, side, selector, body, module


def add_writer(graph, body, module, selector, destination, index):
    added = GraphEdits(graph["revision"], graph["next_id"])
    sink = added.node("parameter", name="destination", ty="path")
    function = writer(added, sink, index)
    site = branch(added, selector, destination, function, index)
    containing = graph["nodes"][str(body)]
    package = graph["nodes"][str(module)]
    added.requests.extend([
        dict(op="replace", id=body, node=dict(
            containing, statements=[*containing["statements"], site])),
        dict(op="replace", id=module, node=dict(
            package, functions=[*package["functions"], function])),
    ])
    return added.requests[1:]


def study(binary, writers):
    with TemporaryDirectory(prefix="output-role-scale-") as temporary:
        root = Path(temporary)
        graph = root / "program.spg.json"
        entry, output, side, selector, body, module = build(binary, graph, writers)

        def deliver(name, edits=(), revision=1):
            reply, result = call(binary, graph, "deliver", dict(
                revision=revision, edits=list(edits), output=name))
            return reply["isError"], result

        failed, ordinary = deliver("ordinary")
        assert not failed, ordinary
        policy = dict(kind="requirement", statement="Publish the same output only on success",
                      retained=True, targets=[entry], publish_output_on_success=output)
        failed, protected = deliver("protected", [dict(op="insert", node=policy)])
        assert not failed, protected
        after = json.loads(graph.read_bytes())
        assert after["revision"] == 2

        checks = {}
        destination = root / "destination"
        for name in ("ordinary", "protected"):
            evaluated = 0
            for index in range(writers):
                for status in (0, 1):
                    destination.write_bytes(b"previous result")
                    result = run([root / name, "destination", "side", str(index), str(status)],
                                 cwd=root, capture_output=True, timeout=5)
                    assert result.returncode == status, result
                    expected = str(index).encode()
                    if name == "protected" and status:
                        expected = b"previous result"
                    assert destination.read_bytes() == expected, (name, index, status)
                    evaluated += 1
            checks[name] = evaluated

        extra = add_writer(after, body, module, selector, side, writers)
        original = graph.read_bytes()
        failed, refusal = deliver("with-extra-writer", extra, revision=2)
        assert failed and refusal["diagnostics"][0]["code"] == "output_commit_invalid_path", refusal
        assert refusal["diagnostics"][0]["file_effect"]["parameter"] == side
        assert graph.read_bytes() == original and not (root / "with-extra-writer").exists()
        assert sha256((root / "protected").read_bytes()).hexdigest() == protected["artifact"]["sha256"]
        return dict(independent_writers=writers, structural_edits_to_activate=1, verified=checks,
                    ordinary_sha256=ordinary["artifact"]["sha256"],
                    protected_sha256=protected["artifact"]["sha256"],
                    refused_an_added_side_write=refusal["diagnostics"][0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("--writers", type=int, default=200)
    args = parser.parse_args()
    if not 1 <= args.writers <= 200:
        parser.error("use 1 to 200 writers")
    print(json.dumps(study(args.mizume.resolve(), args.writers), indent=2))


if __name__ == "__main__":
    main()
