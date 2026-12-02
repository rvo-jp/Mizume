"""Issue the existing typed PMTiles steps as a shared library for range providers."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from struct import pack, pack_into, unpack

from benchmarks.files.parquet_row_groups.compact import Edits, uleb_dependency
from benchmarks.files.pmtiles_graph_directory.construction import fixture
from benchmarks.files.pmtiles_graph_directory.coordinates import export_index
from benchmarks.files.pmtiles_graph_directory.directory import (
    MVT_DECODED_CAPACITY, directory_selection, header, parsed_header, selected_directory,
)
from benchmarks.files.pmtiles_graph_directory.range_plan import (
    DIRECTORY_DEPTH_LIMIT, HEADER_BYTES, ROOT_BEYOND_WINDOW, STATE_SIZE, advance_plan, start_plan,
)
from benchmarks.native.native_format import exported_symbols, library_name
from benchmarks.support import ROOT, call


def export(e, name, function, params):
    return e.node("c_export", symbol=name, function=function,
                  signature=dict(params=params, returns="i32"))


def component(*, vector=False):
    edits = Edits()
    coordinate = export_index(edits)
    first_helper = edits.next_id
    sections = parsed_header(edits, vector=vector)
    selection = directory_selection(edits, decoded_capacity=MVT_DECODED_CAPACITY) if vector else directory_selection(edits)
    read_header = header(edits, sections, vector=vector)
    find_range = selected_directory(edits, selection)
    start = start_plan(edits, sections)
    advance = advance_plan(edits, selection)
    exports = [read_header, find_range, start, advance]
    functions = [identifier for identifier, node in edits.component(dependencies=[])["nodes"].items()
                 if identifier >= first_helper and node["kind"] == "function"]
    edits.node("module", name="pmtiles_ranges", functions=functions, exports=exports)
    open_plan = export(edits, "pmtiles_plan_start", start, ["const_u8_bytes", "size", "size", "size", "mutable_u8_bytes"])
    continue_plan = export(edits, "pmtiles_plan_advance", advance,
                           ["const_u8_bytes", "const_u8_bytes", "size", "size", "mutable_u8_bytes"])
    name = "pmtiles_mvt_gzip_header" if vector else "pmtiles_png_header"
    boundary = export(edits, name, read_header, ["const_u8_bytes", "mutable_u8_bytes"])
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
    archive = bytearray(fixture(encoded))
    if vector:
        png_header = archive[:127]
        archive[98:100] = b"\x02\x01"
        required(boundary, "Reject a PNG header under the MVT profile", [list(png_header), output(48)], 65)
    record = archive[:127]
    required(boundary, "Return the validated six section fields", [list(record), output(48, record[8:24]+record[40:72])], 0)
    required(boundary, "Reject an unsupported header without writing", [list(record[:-1]), output(48)], 65)
    required(selection, "Return one completely decoded tile range",
             [list(encoded), {"size": 0}, {"size": 0}, {"size": 8}, output(16, pack("<QQ",0,2))], 0)
    required(selection, "Reject an unselected entry that exceeds its section",
             [[2,4,4,1,1,2,2,1,8], {"size":4}, {"size":0}, {"size":8}, output(16)], 65)
    root, root_width, leaf, leaf_width, tile, tile_width = unpack("<6Q", record[8:24]+record[40:72])
    state = pack("<10Q", 0, len(archive), leaf, leaf_width, tile, tile_width, root, root_width, 0, 1)
    final = pack("<10Q", 0, len(archive), leaf, leaf_width, tile, tile_width, tile, 2, 1, 0)
    required(open_plan, "Plan the bounded initial root window",
             [list(archive), {"size": len(archive)}, {"size": 0}, {"size": len(archive)}, output(STATE_SIZE, state)], 1)
    required(open_plan, "Plan the same root after reading just the fixed header",
             [list(record), {"size": len(archive)}, {"size": 0}, {"size": HEADER_BYTES}, output(STATE_SIZE, state)], 1)
    required(open_plan, "Do not plan from a short first response",
             [list(archive[:-1]), {"size": len(archive)}, {"size": 0}, {"size": len(archive)}, output(STATE_SIZE)], 65)
    shifted = bytearray(archive)
    pack_into("<Q", shifted, 8, len(archive))
    required(open_plan, "Reject an initial root beyond the fetched window",
             [list(shifted), {"size": len(shifted)}, {"size": 0}, {"size": len(shifted)}, output(STATE_SIZE)], ROOT_BEYOND_WINDOW)
    required(open_plan, "Reject a tile ID outside zooms 0 through 31",
             [list(archive), {"size": len(archive)}, {"size": 1 << 63}, {"size": len(archive)}, output(STATE_SIZE)], 65)
    required(continue_plan, "Plan the selected absolute tile range",
             [list(encoded), list(state), {"size": root}, {"size": root_width}, output(STATE_SIZE, final)], 0)
    required(continue_plan, "Reject a mismatched response range",
             [list(encoded), list(state), {"size": root+1}, {"size": root_width}, output(STATE_SIZE)], 65)
    required(continue_plan, "Do not advance a completed tile selection",
             [list(encoded), list(final), {"size": tile}, {"size": 2}, output(STATE_SIZE)], 65)
    required(continue_plan, "Refuse a fourth directory link that would require a fifth visit",
             [[1,0,0,1,1], list(pack("<10Q", 0, 300, 200, 20, 240, 40, 200, 10, 3, 1)),
              {"size": 200}, {"size": 10}, output(STATE_SIZE)], DIRECTORY_DEPTH_LIMIT)
    return edits.component(dependencies=[uleb_dependency()])


def publish(compiler, work, *, vector=False):
    work.mkdir()
    copyfile(ROOT / "stdlib/numeric.spg.json", work / "numeric.spg.json")
    source = work / "ranges.component.json"
    spec = component(vector=vector)
    source.write_text(json.dumps(spec, separators=(",", ":")) + "\n")
    library = work / library_name("pmtiles-mvt-ranges" if vector else "pmtiles-ranges")
    response, receipt = call(compiler, work / "ranges.spg.json", "deliver", dict(
        revision=0, edits=[dict(op="assemble_component", component=source.name)],
        artifact="dylib", output=library.name,
    ))
    verified = 15 if vector else 14
    assert not response["isError"] and len(receipt["verified_requirements"]) == verified, receipt
    name = "pmtiles_mvt_gzip_header" if vector else "pmtiles_png_header"
    assert exported_symbols(library) == {"tile_index", name, "pmtiles_directory_step",
                                         "pmtiles_plan_start", "pmtiles_plan_advance"}
    return dict(library=library.name, sha256=sha256(library.read_bytes()).hexdigest(), verified=verified)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda path: Path(path).resolve())
    parser.add_argument("work", type=lambda path: Path(path).resolve())
    parser.add_argument("--vector", action="store_true", help="require gzip-compressed MVT tiles")
    print(json.dumps(publish(**vars(parser.parse_args())), indent=2))
