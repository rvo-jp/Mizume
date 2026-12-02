"""Issue the HTTP-independent MVT planner and approval checks as one static archive."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from benchmarks.files.parquet_row_groups.compact import Edits
from benchmarks.files.pmtiles_graph_directory.directory import CAPACITY, MVT_DECODED_CAPACITY, read_word
from benchmarks.files.pmtiles_graph_directory.range_exports import component
from benchmarks.files.pmtiles_graph_directory.range_plan import FIRST_WINDOW, MAX_DIRECTORIES, MAX_TILE_BYTES, STATE_FIELDS, STATE_SIZE
from benchmarks.files.pmtiles_vector_properties.native_support import dependency, digest_check, source
from benchmarks.support import call


MODULES = ("pmtiles", "pmtiles_ranges", "approved_mvt_payload")


def spec():
    original = component(vector=True)
    nodes = original["nodes"]
    e = Edits(next_id=max(nodes) + 1)
    verify = digest_check(e)
    tile, digest = [e.parameter(name, "byte_view") for name in ("tile", "sha256")]
    valid = e.call(verify, e.read(tile), e.read(digest))
    result = e.node("if_value", condition=valid, when_true=e.integer(1), when_false=e.integer(0), returns="i32")
    entry = e.function("check_tile_digest", [tile, digest], "i32", [], result)
    functions = [verify, entry]
    signed = e.node("c_export", symbol="check_tile_digest", function=entry, signature={
        "params": ["const_u8_bytes", "const_u8_bytes"], "returns": "i32",
    })
    for data, digest_text, outcome in ((b"abc", sha256(b"abc").hexdigest(), 1), (b"abc", "0" * 64, 0)):
        e.node("requirement", statement="Compare exact compressed bytes with the approval",
               retained=True, targets=[signed], inputs=[list(data), list(digest_text.encode())], expected_result=outcome)

    text = e.parameter("text", "byte_view")
    checked = e.node("if_value", condition=e.call(6007, e.read(text)),
                     when_true=e.integer(1), when_false=e.integer(0), returns="i32")
    utf8 = e.function("check_mvt_text", [text], "i32", [], checked)
    functions.append(utf8)
    utf8_export = e.node("c_export", symbol="check_mvt_text", function=utf8,
                         signature={"params": ["const_u8_bytes"], "returns": "i32"})
    for data, status in ((b"utf8", 1), (b"\xff", 0)):
        e.node("requirement", statement="Permit only UTF-8 text in a report",
               retained=True, targets=[utf8_export], inputs=[list(data)], expected_result=status)

    for field in ("request_offset", "request_size"):
        state = e.parameter("plan", "byte_view")
        exact = e.binary("size_equal", e.length(e.read(state)), e.size(STATE_SIZE))
        limb = read_word(e, lambda: e.read(state), STATE_FIELDS.index(field) * 8)
        value = e.node("if_value", condition=exact, when_true=limb, when_false=e.size(0), returns="size")
        name = "pmtiles_" + field
        accessor = e.function(name, [state], "size", [], value)
        functions.append(accessor)
        e.node("c_export", symbol=name, function=accessor,
               signature={"params": ["const_u8_bytes"], "returns": "size"})
    public = [function for function in functions if function != verify]
    e.node("module", name="approved_mvt_payload", functions=functions, exports=public)
    deps = original["dependencies"] + [
        dependency("apps/sha256-export/export.component.json", "sha256",
                   {6000: ("return_record", "sha256_start"), 6001: ("function", "sha256_start"),
                    6002: ("function", "sha256_absorb_block"), 6003: ("function", "sha256_finish")}),
        dependency("apps/sha256-export/export.component.json", "sha256_approval",
                   {6004: ("return_record", "parse_expected_digest"), 6005: ("function", "parse_expected_digest"),
                    6006: ("function", "digest_matches")}),
        dependency("apps/utf8-check/checker.component.json", "utf8", {6007: ("function", "valid_utf8")}),
    ]
    return e.component(nodes=nodes, dependencies=deps)


def publish(compiler, work):
    work.mkdir()
    component = spec()
    for name in {d["source"]["snapshot"] for d in component["dependencies"]}:
        (work / name).write_bytes(source("stdlib/" + name))
    (work / "http.component.json").write_text(json.dumps(component, separators=(",", ":")) + "\n")
    graph = work / "http.spg.json"
    reply, receipt = call(compiler, graph, "deliver", {
        "revision": 0, "edits": [{"op": "assemble_component", "component": "http.component.json"}],
        "artifact": "static_archive", "output": "pmtiles-http.a",
    })
    assert not reply["isError"] and len(receipt["verified_requirements"]) == 19, receipt
    reply, overview = call(compiler, graph, "overview", {"include_snapshot_sha256": True})
    assert not reply["isError"], overview
    reply, header = call(compiler, graph, "build", {
        "revision": overview["revision"], "snapshot_sha256": overview["snapshot_sha256"],
        "artifact": "c_header", "output": "pmtiles-http.h",
    })
    assert not reply["isError"] and header["revision"] == receipt["revision"]
    values = {
        "initial_window": FIRST_WINDOW, "directory_capacity": CAPACITY,
        "directory_decoded_capacity": MVT_DECODED_CAPACITY, "tile_capacity": MAX_TILE_BYTES,
        "plan_capacity": STATE_SIZE, "directory_visits": MAX_DIRECTORIES,
    }
    (work / "pmtiles-constants.h").write_text("#pragma once\n#include <cstddef>\n"
        + "".join(f"inline constexpr std::size_t {name} = {value};\n" for name, value in values.items()))
    pins = {}
    for module in MODULES:
        reply, pin = call(compiler, graph, "overview", {"view": "module_pin", "module": module})
        assert not reply["isError"] and pin["module"] == module and pin["scope"] == "module", pin
        pins[module] = pin["sha256"]
    (work / "module-pins.json").write_text(json.dumps(pins, indent=2, sort_keys=True) + "\n")
    archive_sha = sha256((work / "pmtiles-http.a").read_bytes()).hexdigest()
    assert archive_sha == receipt["artifact"]["sha256"]
    return {"archive_sha256": archive_sha, "verified": len(receipt["verified_requirements"]),
            "spg_sha256": sha256(graph.read_bytes()).hexdigest(), "module_pins": pins,
            "header_sha256": sha256((work / "pmtiles-http.h").read_bytes()).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("compiler", "work"):
        parser.add_argument(key, type=lambda name: Path(name).resolve())
    print(json.dumps(publish(**vars(parser.parse_args())), indent=2))
