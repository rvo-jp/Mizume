"""Try reducing one SHA-256 file callback per 64 bytes to one per 32 KiB."""

from argparse import ArgumentParser
import json
from pathlib import Path

from benchmarks.support import GraphEdits, ROOT, call


WINDOW = 32768


def write(path, data):
    nodes = data.pop("nodes")
    header = json.dumps(data, indent=2)
    rows = ["    " + json.dumps(identity) + ": " + json.dumps(node, separators=(",",":"))
            for identity, node in nodes.items()]
    path.write_text(header[:-2] + ',\n  "nodes": {\n' + ",\n".join(rows) + "\n  }\n}\n")


def native_accepted(compiler, snapshot, tool, payload):
    response, result = call(compiler, snapshot, tool, payload)
    if response["isError"]:
        raise ValueError(result)
    return result


def window(compiler, module, components):
    source = json.loads(module.read_bytes())
    nodes = source["nodes"]
    sha = {n["name"]:(int(i), n) for i, n in nodes.items() if n["kind"] in ("module", "function")}
    module_id, definition = sha["sha256"]
    update, prototype = sha["sha256_absorb_block"]
    state_type = prototype["returns"]
    e = GraphEdits(revision=source["revision"], next_id=source["next_id"])
    n, r, b = e.node, e.read, e.binary

    def size(x):
        return n("size", value=x)

    def bind(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def block(*statements):
        return n("block", statements=list(statements))

    state = n("parameter", name="state", ty=state_type)
    fragment = n("parameter", name="window", ty="byte_view")
    index = n("parameter", name="block_index", ty="size")
    length = bind("bytes", "size", n("view_len", view=r(fragment)))
    blocks = bind("complete_blocks", "size", b("size_shift_right", r(length), size(6)))
    offset = bind("block_offset", "size", b("size_multiply", r(index), size(64)))
    consumed = bind("complete_bytes", "size", b("size_multiply", r(blocks), size(64)))
    current = bind("digest_state", state_type, r(state))

    def absorb(start, end):
        piece = n("view_slice", view=r(fragment), start=start, end=end)
        next_state = n("call", function=update, args=[r(current), piece])
        return n("set", binding=current, value=next_state)

    scan = n("for_range", index=index, start=size(0), end=r(blocks),
             body=block(offset, absorb(r(offset), b("size_add", r(offset), size(64)))))
    finish = n("if", condition=b("size_less_than", r(consumed), r(length)),
               then_block=block(absorb(r(consumed), r(length))), else_block=block())
    reject = n("call", function=update, args=[r(state), r(fragment)])
    bounded = n("if", condition=b("size_less_than", r(length), size(WINDOW+1)),
                then_block=block(scan, finish),
                else_block=block(n("set", binding=current, value=reject)))
    apply = n("function", name="sha256_absorb_window", params=[state, fragment],
              returns=state_type, body=block(length, blocks, consumed, current, bounded), result=r(current))
    definition["functions"].append(apply)
    definition["exports"].append(apply)
    e.requests.append(dict(op="replace", id=module_id, node=definition))
    e.commit(compiler, module)
    write(module, json.loads(module.read_bytes()))
    pin = native_accepted(compiler, module, "overview", dict(view="module_pin", module="sha256"))
    for path in components:
        spec = json.loads(path.read_bytes())
        (dep,) = (d for d in spec["dependencies"] if d["module"] == "sha256")
        dep["source"]["sha256"] = pin["sha256"]
        (step,) = (binding for binding in dep["bindings"].values() if binding.get("name") == "sha256_absorb_block")
        step["name"] = "sha256_absorb_window"
        (fold,) = (node for node in spec["nodes"].values() if node["kind"] == "fold_file")
        assert fold["max_buffer_bytes"] == WINDOW and fold["block"]["width"] == 64
        fold["block"]["width"] = WINDOW
        write(path, spec)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    args = parser.parse_args()
    window(args.compiler, ROOT / "stdlib/sha256.spg.json",
           [ROOT / "apps/sha256-file/digest.component.json", ROOT / "apps/sha256-export/export.component.json"])


if __name__ == "__main__":
    main()
