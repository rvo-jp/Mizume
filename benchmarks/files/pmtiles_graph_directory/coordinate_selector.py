"""Publish the existing PMTiles selector with a checked coordinate entry."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile

from benchmarks.files.parquet_row_groups.compact import Edits
from benchmarks.files.pmtiles_graph_directory.coordinates import coordinate_at, coordinate_index
from benchmarks.support import call


def replace_entry(component):
    nodes = {int(identifier): node for identifier, node in component["nodes"].items()}
    entry = component["entry"]
    command_id, command = next((key, node) for key, node in nodes.items() if node["kind"] == "command_line")
    parser, = command["parsers"]
    old_source = nodes[entry]["params"][0]
    edits = Edits(next_id=max(nodes) + 1)
    lookup = edits.node(**{**nodes[entry], "name": "select_tile_by_id"})
    convert, record, fields = coordinate_index(edits)
    source = edits.parameter("source", "path")
    output = edits.parameter("staged_png", "path")
    coordinates = [edits.parameter(name, "size") for name in ("zoom", "column", "row")]
    checked = edits.local("tile", {"record": record}, edits.call(convert, *map(edits.read, coordinates)))
    lookup_result = edits.call(lookup, edits.read(source), edits.read(output),
                               edits.get(edits.read(checked), fields["tile_id"]))
    returned = edits.node("if_value", condition=edits.get(edits.read(checked), fields["valid"]),
                          when_true=lookup_result, when_false=edits.integer(64), returns="i32")
    edits.replace(entry, kind="function", name="select_tile", params=[source, output, *coordinates],
                  body=edits.block(checked), returns="i32", result=returned)
    edits.replace(command_id, **{**command,
        "help": "Usage: select-pmtiles INPUT STAGING_PATH Z X Y\n",
        "parsers": [{**parser, "parameter": parameter} for parameter in coordinates],
    })
    for identifier, node in nodes.items():
        if node["kind"] != "requirement" or node["targets"] != [entry]:
            continue
        updated = dict(node)
        if "argv" in node:
            archive, destination, text = node["argv"]
            tile_id = int(text)
            zoom = ((3 * tile_id + 1).bit_length() - 1) // 2
            side = 1 << zoom
            x, y = coordinate_at(tile_id - (side * side - 1) // 3, side)
            updated["argv"] = [archive, destination, str(zoom), str(x), str(y)]
        if "file_read_limits" in node:
            updated["file_read_limits"] = [
                {**rule, "parameter": source} if rule.get("parameter") == old_source else rule
                for rule in node["file_read_limits"]
            ]
        if updated != node:
            edits.replace(identifier, **updated)
    for sample in (("32", "0", "0"), ("0", "1", "0"), ("31", "0", str(1 << 31))):
        edits.node("requirement", targets=[entry], retained=True, exit_code=64,
                   statement=f"Reject coordinates {sample} before opening the archive.",
                   argv=["missing-archive", "output", *sample],
                   files=dict(setup=dict(output="previous"), expect=dict(output="previous")))
    return edits.component(dependencies=component["dependencies"], nodes=nodes, entry=entry)


def publish(compiler, previous, output):
    spec = replace_entry(json.loads((previous / "tile.component.json").read_bytes()))
    output.mkdir()
    copyfile(previous / "numeric.spg.json", output / "numeric.spg.json")
    definition = output / "tile.component.json"
    definition.write_text(json.dumps(spec, separators=(",", ":")) + "\n")
    graph = output / "tile.spg.json"
    assembled = dict(op="assemble_component", component=definition.name)
    reply, report = call(compiler, graph, "deliver",
                         dict(revision=0, edits=[assembled], output="select-pmtiles"))
    expected = sum(node["kind"] == "requirement" and "exit_code" in node for node in spec["nodes"].values())
    assert not reply["isError"] and len(report["verified_requirements"]) == expected, report
    return dict(spg_sha256=sha256(graph.read_bytes()).hexdigest(),
                artifact_sha256=report["artifact"]["sha256"], retained_cases=expected)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("compiler", "previous_trial", "output"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    arguments = parser.parse_args()
    print(json.dumps(publish(arguments.compiler, arguments.previous_trial, arguments.output), indent=2))
