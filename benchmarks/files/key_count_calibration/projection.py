"""Derive a temporary counting projection from the existing CSV reader."""
import json
from pathlib import Path
import sys

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT


def build(binary, work, validate_only=False):
    source, = (ROOT / "apps" / "csv-redact").glob("*.component.json")
    spec = json.loads(source.read_bytes())
    nodes = spec["nodes"]
    fold, = (node for node in nodes.values() if node["kind"] == "fold_file")
    output = fold["output"]
    splice = output.pop("line_splice")
    del nodes[str(output.pop("keep_line"))]
    row = fold["line"]["binding"]
    next_id = max(map(int, nodes)) + 1

    def add(kind, **fields):
        nonlocal next_id
        node = next_id
        nodes[str(node)] = dict(kind=kind, **fields)
        next_id += 1
        return node

    def copy_bound(name):
        old = nodes[str(splice["range"][name])]
        read = nodes[str(old["value"])]
        assert old["kind"] == "record_get" and read["kind"] == "read"
        return add("record_get", field=old["field"], value=add("read", binding=read["binding"]))

    def endpoint(name, operation):
        first = add("view_byte", view=add("read", binding=row), index=copy_bound("start"))
        quoted = add("binary", op="equal", left=first, right=add("i32", value=34))
        inside = add("binary", op=operation, left=copy_bound(name), right=add("size", value=1))
        return add("if_value", returns="size", condition=quoted, when_true=inside,
                   when_false=splice["range"][name])

    output["line_range"] = dict(start=endpoint("start", "size_add"), end=endpoint("end", "size_subtract"))
    output["keep_line"] = splice["when"]
    if validate_only:
        body = nodes[str(output["keep_line"])]
        del nodes[str(body["left"])]
        right = nodes.pop(str(body["right"]))
        del nodes[str(right["value"])]
        nodes[str(output["keep_line"])] = dict(kind="bool", value=False)
    output["max_bytes"] = 1024 ** 2
    output["count_keys"] = {"max_keys": 8192, "max_key_bytes": 256 * 1024}
    for id, node in list(nodes.items()):
        if node["kind"] == "requirement" and "exit_code" in node:
            del nodes[id]
        if node["kind"] == "command_line":
            node["help"] = "Usage: csv-key-count INPUT OUTPUT COLUMN\n"
        if node["kind"] == "function" and node["name"] == "csv_redact":
            node["name"] = "csv_key_count"

    add(
        "requirement", statement="Select the named column and retain non-adjacent counts",
        targets=[spec["entry"]], retained=True, exit_code=0, argv=["-", "-", "key"],
        streams=dict(stdin='other,key,x\n1,a,1\n2,"b",3\n2,"a",3\n4,b,4\n5,"a""b",4\n',
                     stdout="" if validate_only else 'a\t2\na""b\t1\nb\t2\n', stderr=""),
    )
    path = work / "spec" / "csv-key-count"
    path.mkdir(parents=True, exist_ok=True)
    component = path / "count.component.json"
    component.write_text(json.dumps(spec))
    candidate = work / "generated"
    candidate.mkdir(exist_ok=True)
    publish_component(binary, candidate / "app.spg.json", component)
    return candidate / "csv-key-count"


if __name__ == "__main__":
    print(build(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve(strict=True),
                validate_only=len(sys.argv) > 3 and sys.argv[3] == "--validate-only"))
