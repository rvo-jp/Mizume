"""Issue the existing typed PMTiles steps as a shared library for range providers."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from struct import pack

from benchmarks.files.parquet_row_groups.compact import Edits, uleb_dependency
from benchmarks.files.pmtiles_graph_directory.construction import fixture
from benchmarks.files.pmtiles_graph_directory.coordinates import export_index
from benchmarks.files.pmtiles_graph_directory.directory import header, selected_directory
from benchmarks.native.native_format import exported_symbols, library_name
from benchmarks.support import ROOT, call


def export(e, name, function, params):
    return e.node("c_export", symbol=name, function=function,
                  signature=dict(params=params, returns="i32"))


def component():
    edits = Edits()
    coordinate = export_index(edits)
    read_header = header(edits)
    find_range = selected_directory(edits)
    edits.node("module", name="pmtiles_ranges", functions=[read_header, find_range],
               exports=[read_header, find_range])
    boundary = export(edits, "pmtiles_png_header", read_header, ["const_u8_bytes", "mutable_u8_bytes"])
    selection = export(edits, "pmtiles_directory_step", find_range,
                       ["const_u8_bytes", "size", "size", "size", "mutable_u8_bytes"])

    def required(function, label, inputs, status):
        edits.node("requirement", statement=label, retained=True, targets=[function],
                   inputs=inputs, expected_result=status)

    def output(length, expect=None):
        start = bytes([31]) * length
        return dict(output=dict(initial=list(start), expected=list(start if expect is None else expect)))

    required(coordinate, "Known public Terrarium coordinate",
             [{"size": 9}, {"size": 511}, {"size": 0}], {"size": 349524})
    encoded = b"\x01\x00\x01\x02\x01"
    record = fixture(encoded)[:127]
    required(boundary, "Return the validated six section fields", [list(record), output(48, record[8:24]+record[40:72])], 0)
    required(boundary, "Reject an unsupported header without writing", [list(record[:-1]), output(48)], 65)
    required(selection, "Return one completely decoded tile range",
             [list(encoded), {"size": 0}, {"size": 0}, {"size": 8}, output(16, pack("<QQ",0,2))], 0)
    required(selection, "Reject an unselected entry that exceeds its section",
             [[2,4,4,1,1,2,2,1,8], {"size":4}, {"size":0}, {"size":8}, output(16)], 65)
    return edits.component(dependencies=[uleb_dependency()])


def publish(compiler, work):
    work.mkdir()
    copyfile(ROOT / "stdlib/numeric.spg.json", work / "numeric.spg.json")
    source = work / "ranges.component.json"
    spec = component()
    source.write_text(json.dumps(spec, separators=(",", ":")) + "\n")
    library = work / library_name("pmtiles-ranges")
    response, receipt = call(compiler, work / "ranges.spg.json", "deliver", dict(
        revision=0, edits=[dict(op="assemble_component", component=source.name)],
        artifact="dylib", output=library.name,
    ))
    assert not response["isError"] and len(receipt["verified_requirements"]) == 5, receipt
    assert exported_symbols(library) == {"tile_index", "pmtiles_png_header", "pmtiles_directory_step"}
    return dict(library=library.name, sha256=sha256(library.read_bytes()).hexdigest(), verified=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda path: Path(path).resolve())
    parser.add_argument("work", type=lambda path: Path(path).resolve())
    print(json.dumps(publish(**vars(parser.parse_args())), indent=2))
