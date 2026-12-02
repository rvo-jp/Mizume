"""Assemble a local MVT CLI from the same planner used by the HTTPS consumer."""
import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

from benchmarks.files.parquet_row_groups.compact import Edits
from benchmarks.files.pmtiles_graph_directory.directory import CAPACITY, MVT_DECODED_CAPACITY
from benchmarks.files.pmtiles_graph_directory.range_plan import (
    DIRECTORY_DEPTH_LIMIT, HEADER_BYTES, MAX_DIRECTORIES, MAX_TILE_BYTES, ROOT_BEYOND_WINDOW, STATE_SIZE,
)
from benchmarks.files.pmtiles_vector_properties.compare import reference
from benchmarks.files.pmtiles_vector_properties.native_support import NAME, PROPERTIES, REPORT_LIMIT, source, warning
from benchmarks.files.pmtiles_vector_properties.prove import raw_fixture, wrap
from benchmarks.support import call

def buffer(e, name, size):
    node = e.node("byte_buffer", name=name)
    fill = e.node("append_repeated_byte", buffer=node, value=e.integer(0), count=size)
    return node, fill


def view(e, buffer, *, writable=False):
    return e.node("buffer_view", buffer=buffer, writable=writable)


def copy(e, source_view, output):
    return e.node("view_copy", source=source_view, output=view(e, output, writable=True), offset=e.size(0))


def native_import(e, archive, name, arguments, result_type, fields):
    return e.node("c_import", symbol=name, archive={"dependency": archive},
                  signature={"params": arguments + ["mutable_u8_bytes"], "returns": "i32"},
                  result={"record": result_type, "returned": fields["status"],
                          "lengths": [{"parameter": len(arguments), "field": fields["length"]}]})


def check_foreign(e, result, fields, limit):
    return e.both(e.binary("equal", e.get(e.read(result), fields["status"]), e.integer(0)),
                  e.size_at_most(e.get(e.read(result), fields["length"]), e.size(limit)))


def foreign_status(e, result, fields):
    code = e.get(e.read(result), fields["status"])
    return e.node("if_value", condition=e.binary("equal", code, e.integer(0)),
                  when_true=e.integer(65), when_false=e.get(e.read(result), fields["status"]),
                  returns="i32")


def read_selected(e, functions, file_path, tile, compressed, status, inflate, result_type, fields):
    r, b, n, z, i = e.read, e.binary, e.node, e.size, e.integer
    extent = e.parameter("file_extent", "size")
    source_path = r(file_path)
    scope = n("with_file_input", path=source_path, extent=extent, body=0)

    def range_buffer(name, offset, length):
        return n("byte_buffer", name=name, range={"input": scope, "offset": offset, "length": length})

    def select(name, state):
        return e.call(functions[f"pmtiles_request_{name}"], view(e, state))

    # The shared planner permits a separately read fixed header for local input.
    header = range_buffer("fixed_header", z(0), z(HEADER_BYTES))
    current, filled = buffer(e, "current_plan", i(STATE_SIZE))
    next_plan, next_filled = buffer(e, "next_plan", i(STATE_SIZE))
    expanded, expanded_filled = buffer(e, "expanded_directory", i(MVT_DECODED_CAPACITY))
    start = e.call(functions["open_pmtiles_range_plan"], view(e, header), r(extent), r(tile), z(HEADER_BYTES),
                   view(e, current, writable=True))

    offset = e.local("directory_offset", "size", select("offset", current))
    width = e.local("directory_width", "size", select("size", current))
    packed = range_buffer("directory", r(offset), r(width))
    inflated = e.local("inflated_directory", {"record": result_type},
                       n("unsafe_c_call", **{"import": inflate, "args": [
                           view(e, packed), view(e, expanded, writable=True),
                       ]}))
    data = n("view_slice", view=view(e, expanded), start=z(0), end=e.get(r(inflated), fields["length"]))
    step = e.call(functions["advance_pmtiles_range_plan"], data, view(e, current), r(offset), r(width),
                  view(e, next_plan, writable=True))
    keep = e.when(e.negate(copy(e, view(e, next_plan), current)), [e.put(status, i(65))])
    progressed = [e.put(status, step), e.when(b("less_than", r(status), i(2)), [keep])]
    bounded = e.both(b("size_less_than", z(0), r(width)), e.size_at_most(r(width), z(CAPACITY)))
    read_directory = e.when(bounded, [packed, inflated,
        e.when(check_foreign(e, inflated, fields, MVT_DECODED_CAPACITY), progressed,
               [e.put(status, foreign_status(e, inflated, fields))])], [e.put(status, i(65))])
    visit = e.repeat(b("equal", r(status), i(1)), offset, width, read_directory)

    tile_length = e.local("tile_length", "size", select("size", current))
    selected = range_buffer("selected_tile", select("offset", current), r(tile_length))
    accepted = e.both(b("size_less_than", z(0), r(tile_length)),
                      e.size_at_most(r(tile_length), z(MAX_TILE_BYTES)))
    copy_tile = e.when(accepted, [selected, n("append_repeated_byte", buffer=compressed, value=i(0),
                                            count=e.narrow(r(tile_length))), e.when(
        e.negate(copy(e, view(e, selected), compressed)), [e.put(status, i(65))],
    )], [e.put(status, i(65))])
    ready = e.when(b("equal", r(status), i(0)), [tile_length, copy_tile])
    unsupported = e.when(e.either(*(b("equal", r(status), i(code)) for code in (DIRECTORY_DEPTH_LIMIT, ROOT_BEYOND_WINDOW))),
                         [e.put(status, i(65))])
    safe = e.when(e.size_at_most(z(HEADER_BYTES), r(extent)), [
        header, current, filled, next_plan, next_filled, expanded, expanded_filled,
        e.put(status, start), visit, ready, unsupported,
    ], [e.put(status, i(65))])
    e.replace(scope, kind="with_file_input", path=source_path, extent=extent, body=e.block(safe))
    return scope


def project(e, functions, compressed, args, status, inflate, properties, result_type, fields):
    r, i, n = e.read, e.integer, e.node
    file_path, destination, approval, layer, key, kind = args
    decoded, fill_decoded = buffer(e, "expanded_tile", i(MAX_TILE_BYTES))
    output, fill_output = buffer(e, "attribute_report", i(REPORT_LIMIT))

    def invoke(name, binding, arguments):
        return e.local(name, {"record": result_type}, n("unsafe_c_call", **{"import": binding, "args": arguments}))

    def limited_view(source_buffer, result):
        return n("view_slice", view=view(e, source_buffer), start=e.size(0),
                 end=e.get(r(result), fields["length"]))

    def failed(label, result=None):
        code = i(65) if result is None else foreign_status(e, result, fields)
        return [*warning(e, label), e.put(status, code)]

    inflated = invoke("inflated_tile", inflate, [view(e, compressed), view(e, decoded, writable=True)])
    report = invoke("attributes", properties, [
        limited_view(decoded, inflated), r(layer), r(key), r(kind), view(e, output, writable=True),
    ])
    terminate = n("truncate_bytes", buffer=output, length=e.get(r(report), fields["length"]))
    save = n("save_bytes", buffer=output, path=r(destination), protect_inputs=[r(file_path)], regular_destination=True)
    verified = lambda data: e.binary("equal", e.call(functions["check_mvt_text"], data), i(1))
    utf8 = e.when(verified(view(e, output)), [save], failed("invalid_report_utf8"))
    accept = e.when(check_foreign(e, report, fields, REPORT_LIMIT), [terminate, utf8], failed("invalid_mvt_properties", report))
    render = e.when(check_foreign(e, inflated, fields, MAX_TILE_BYTES),
                    [output, fill_output, report, accept], failed("invalid_mvt_gzip", inflated))
    names = e.both(*(verified(r(parameter)) for parameter in (layer, key, kind)))
    valid = e.when(names, [decoded, fill_decoded, inflated, render], failed("invalid_query_utf8"))
    matches = e.binary("equal", e.call(functions["check_tile_digest"], view(e, compressed), r(approval)), i(1))
    return e.when(matches, [valid], failed("tile_hash_mismatch"))


def requirements(e, entry):
    shape = raw_fixture().SerializeToString()
    compressed = gzip.compress(shape, mtime=0)
    approved = sha256(compressed).hexdigest()

    def test(statement, setup, argv, exit_code, expected=None, diagnostic=None):
        files = {"setup": {name: list(contents) for name, contents in setup.items()}}
        if expected is not None:
            files["expect"] = files["setup"] | {argv[1]: list(expected)}
        fields = {"files": files} if files["setup"] or "expect" in files else {}
        if diagnostic is not None:
            fields["streams"] = {"stdout": "", "stderr": json.dumps({"error": diagnostic}, separators=(",", ":")) + "\n"}
        e.node("requirement", statement=statement, targets=[entry], retained=True,
               argv=argv, exit_code=exit_code, **fields)

    source = bytes(wrap(compressed))
    report = b"".join((json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n")
                      .encode() for row in reference(shape, "north", "value"))
    argv = ["input", "output", "0", "0", "0", approved, "north", "value", "string"]
    failed = {"input": source, "output": b"existing report\n"}
    test("Publish the selected dictionary and exact feature identities", {"input": source}, argv, 0, report)
    test("Retain the report if the tile fails approval", failed,
         [*argv[:5], "0" * 64, *argv[6:]], 65, failed["output"], "tile_hash_mismatch")
    test("Retain the report if a property has a different kind", failed,
         [*argv[:8], "sint"], 65, failed["output"], "invalid_mvt_properties")
    test("Retain the report if the requested layer is absent", failed,
         [*argv[:6], "unknown", *argv[7:]], 65, failed["output"], "invalid_mvt_properties")
    test("Do not replace the input archive", {"input": source},
         [argv[0], "input", *argv[2:]], 65, source)
    test("Return absence for a tile not in the directory", failed,
         [*argv[:2], "1", "0", "0", *argv[5:]], 67, failed["output"])
    test("Reject an invalid coordinate before opening the input", {},
         [*argv[:2], "0", "1", "0", *argv[5:]], 64)
    png = bytes(wrap(compressed, vector=False))
    test("Reject the unrelated PNG profile", failed | {"input": png},
         argv, 65, failed["output"])
    damaged = compressed[:-8] + bytes([compressed[-8] ^ 1]) + compressed[-7:]
    test("Reject CRC failure even with the approved compressed bytes",
         failed | {"input": bytes(wrap(damaged))}, [*argv[:5], sha256(damaged).hexdigest(), *argv[6:]],
         65, failed["output"], "invalid_mvt_gzip")


def assemble(pins, planner_pins, first_id):
    imports = {
        "pmtiles": ("tile_index",),
        "pmtiles_ranges": ("open_pmtiles_range_plan", "advance_pmtiles_range_plan"),
        "approved_mvt_payload": ("pmtiles_request_offset", "pmtiles_request_size",
                                 "check_mvt_text", "check_tile_digest"),
    }
    functions = {}
    dependencies = []
    for module, names in imports.items():
        bindings = {}
        for name in names:
            identifier = 6102 + len(functions)
            functions[name] = identifier
            bindings[identifier] = {"kind": "function", "name": name}
        dependencies.append({"module": module, "source": {
            "snapshot": "pmtiles-planner.spg.json", "scope": "module", "sha256": planner_pins[module],
        }, "bindings": bindings})
    e = Edits(next_id=first_id)
    i, n, r = e.integer, e.node, e.read
    # Share published zlib and CLI parsing approvals by name.
    png_profile = json.loads(source("apps/pmtiles-tile/tile.component.json"))
    zlib, = (node for node in png_profile["nodes"].values() if node["kind"] == "native_archive")
    decimal, = (node for node in png_profile["dependencies"] if node["module"] == "decimal")
    parse, success = 6100, 6101
    parse_binding, = (item for item in decimal["bindings"].values() if item["kind"] == "function")
    success_binding, = (item for item in decimal["bindings"].values() if item["kind"] == "return_variant")
    decimal = decimal | {"bindings": {parse: parse_binding, success: success_binding}}
    zlib_archive = n("native_archive", **{key: value for key, value in zlib.items() if key != "kind"})
    attributes = n("native_archive", name="bounded vtzero attribute parser", targets=pins)
    result_type, fields = e.record("CheckedNativeOutput", status="i32", length="size")
    inflate = native_import(e, zlib_archive, "mizume_inflate_directory", ["const_u8_bytes"], result_type, fields)
    properties = native_import(e, attributes, PROPERTIES, ["const_u8_bytes"] * 4, result_type, fields)

    file_path, destination = [e.parameter(name, "path") for name in ("source", "output")]
    coords = [e.parameter(name, "size") for name in ("zoom", "column", "row")]
    query = [e.parameter(name, "byte_view") for name in ("approval", "layer", "attribute", "kind")]
    args = [file_path, destination, *query]
    status = e.local("status", "i32", i(64))
    tile = e.local("tile_id", "size", e.call(functions["tile_index"], *map(r, coords)))
    compressed = n("byte_buffer", name="approved_compressed_tile")
    selected = read_selected(e, functions, file_path, tile, compressed, status, inflate, result_type, fields)
    report = project(e, functions, compressed, args, status, inflate, properties, result_type, fields)
    ordinary = e.when(e.binary("equal", r(status), i(0)), [report])
    valid_coords = e.binary("size_less_than", r(tile), e.size((1 << 64) - 1))
    entry = e.function("select_local_mvt", [file_path, destination, *coords, *query], "i32",
                       [status, tile, compressed, e.when(valid_coords, [selected, ordinary])], r(status))
    n("command_line", entry=entry, help=f"Usage: {NAME} INPUT OUTPUT Z X Y SHA256 LAYER KEY KIND\n",
      parsers=[{"parameter": field, "function": parse, "success": success} for field in coords])
    n("requirement", statement="Bound reads for one local vector tile", targets=[entry], retained=True,
      file_read_limits=[{"parameter": file_path, "scope": "per_invocation",
                         "max_bytes": HEADER_BYTES + MAX_DIRECTORIES * CAPACITY + MAX_TILE_BYTES}])
    requirements(e, entry)
    return e.component(dependencies=[*dependencies, decimal], entry=entry)


def build(compiler, pins, header, planner, work, first_id):
    work.mkdir()
    approvals = json.loads(pins.read_bytes())
    planner_pins = json.loads((planner / "module-pins.json").read_bytes())
    component = assemble(approvals, planner_pins, first_id)
    for name in {item["source"]["snapshot"] for item in component["dependencies"]}:
        data = (planner / "http.spg.json").read_bytes() if name == "pmtiles-planner.spg.json" else source("stdlib/" + name)
        (work / name).write_bytes(data)
    (work / "application.component.json").write_text(json.dumps(component, separators=(",", ":")) + "\n")
    (work / "attributes.h").write_bytes(header.read_bytes())
    graph = work / "vector.spg.json"
    reply, edit = call(compiler, graph, "apply", {"revision": 0, "edits": [
        {"op": "assemble_component", "component": "application.component.json"},
    ]})
    assert not reply["isError"], edit
    archive, = [int(identifier) for identifier, node in json.loads(graph.read_bytes())["nodes"].items()
                if node["kind"] == "native_archive" and node["name"] == "bounded vtzero attribute parser"]
    reply, delivery = call(compiler, graph, "deliver", {"revision": edit["revision"], "edits": [
        {"op": "update_native_archive", "id": archive, "header": "attributes.h", "targets": approvals},
    ], "output": NAME})
    assert not reply["isError"], delivery
    return {"module_pins": planner_pins, "first_id": first_id,
            "artifact_sha256": delivery["artifact"]["sha256"], "verified": len(delivery["verified_requirements"]),
            "spg_sha256": sha256(graph.read_bytes()).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("compiler", "pins", "header", "planner", "work"):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    parser.add_argument("--first-id", type=int, choices=(1, 1001), default=1)
    print(json.dumps(build(**vars(parser.parse_args())), indent=2))
