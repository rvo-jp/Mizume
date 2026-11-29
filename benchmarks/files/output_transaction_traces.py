"""Check deterministic, legal buffer traces against a snapshot-at-save model."""
from argparse import ArgumentParser
from pathlib import Path
from random import Random
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.support import GraphEdits, call


def trace(e, index, target, random, writable):
    refs = [e.node("byte_buffer", name=name) for name in ("first", "second")]
    buffers = [bytearray(), bytearray()]
    operations = list(refs)
    saved = None

    def take(index):
        operations.append(e.node("save_bytes", buffer=refs[index], path=e.read(target)))

    for _ in range(36):
        i = random.randrange(2)
        action = random.choice(("append", "append", "truncate", "save", "overwrite"))
        buffer = buffers[i]
        if action == "append" or (action == "overwrite" and (not writable or not buffer)):
            byte = random.randrange(256)
            operations.append(e.node("append_byte", buffer=refs[i], value=e.integer(byte)))
            buffer.append(byte)
        elif action == "truncate":
            length = random.randrange(len(buffer) + 1)
            operations.append(e.node("truncate_bytes", buffer=refs[i], length=e.node("size", value=length)))
            del buffer[length:]
        elif action == "overwrite":
            position, byte = random.randrange(len(buffer)), random.randrange(256)
            view = e.node("buffer_view", buffer=refs[i], writable=True)
            mutation = e.node("view_write_byte", view=view, index=e.node("size", value=position), value=e.integer(byte))
            operations.append(e.node("let", name=f"write_{len(operations)}", ty="bool", value=mutation))
            buffer[position] = byte
        else:
            take(i)
            saved = bytes(buffer)

    function = e.node("function", name=f"trace_{index}", params=[target], returns="i32",
                      body=e.node("block", statements=operations), result=e.integer(0))
    return function, saved


def build(candidate, work, writable):
    graph = work / "trace.spg.json"
    e = GraphEdits()
    dest = e.node("parameter", name="destination", ty="path")
    selection, status = e.parameters(("selection", "result"))
    random = Random(9128135)
    branches, expected = [], []
    for index in range(64):
        argument = e.node("parameter", name="destination", ty="path")
        function, saved = trace(e, index, argument, random, writable)
        expected.append(saved)
        invoke = e.node("call", function=function, args=[e.read(dest)])
        step = e.node("let", name="execute", ty="i32", value=invoke)
        branches.append(e.node("if", condition=e.binary("equal", e.read(selection), e.integer(index)),
            then_block=e.node("block", statements=[step]), else_block=e.node("block", statements=[])))
    entry = e.node("function", name="publish", params=[dest, selection, status],
                   returns="i32", body=e.node("block", statements=branches), result=e.read(status))
    e.requests.append(dict(op="set_entry", entry=entry))
    assert expected[0] is not None
    e.node("requirement", retained=True, targets=[entry], statement="Publish at success",
           publish_output_on_success=dest, inputs=["path", 0, 0], exit_code=0,
           files={"setup": {"path": "initial"}, "expect": {"path": list(expected[0])}})
    e.commit(candidate, graph)
    reply, result = call(candidate, graph, "deliver", dict(revision=1, edits=[], output="trace"))
    assert not reply["isError"], result
    return expected


def study(candidates):
    executions = 0
    for candidate in candidates:
        for writable in (False, True):
            with TemporaryDirectory(prefix="mizume-buffer-traces-") as temporary:
                root = Path(temporary).resolve()
                traces = build(candidate, root, writable)
                dest = root / "path"
                for index, saved in enumerate(traces):
                    for result in (0, 1, 256, -256):
                        present = index % 2 == 0
                        dest.unlink(missing_ok=True)
                        if present:
                            dest.write_bytes(b"initial")
                        response = run([root / "trace", dest, str(index), str(result)],
                                       cwd=root, capture_output=True, timeout=8)
                        observable = result & 255
                        assert response.returncode == observable, (candidate.name, index, response)
                        output = dest.read_bytes() if dest.exists() else None
                        previous = b"initial" if present else None
                        expected = previous if observable or saved is None else saved
                        assert output == expected, (candidate.name, writable, index, observable, output, expected)
                        executions += 1
    print(f"{executions} executions agreed with the independent saved-prefix model")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", metavar="mizume", type=Path, nargs="+")
    args = parser.parse_args()
    study([binary.resolve() for binary in args.binaries])


if __name__ == "__main__":
    main()
