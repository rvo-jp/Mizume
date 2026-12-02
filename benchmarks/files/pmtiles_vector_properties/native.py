"""Construct and verify a single local native MVT property executable."""
import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run

from benchmarks.files.parquet_row_groups.compact import Edits
from benchmarks.files.pmtiles_graph_directory.directory import MVT_DECODED_CAPACITY
from benchmarks.files.pmtiles_vector_properties.compare import reference
from benchmarks.files.pmtiles_vector_properties.prove import raw_fixture, wrap
from benchmarks.support import ROOT, call


PUBLIC_SOURCE = "9220d147283be39b2f44a4409a59416b24fb2397"
PNG_APP_SHA = "2c1354dda727d1cacac61ff320cfe29828c577188de4812732273e63204acf2e"
PROPERTIES = "mizume_mvt_properties"
REPORT_LIMIT = 4 << 20
TILE_LIMIT = 2 << 20
NAME = "pmtiles-vector-properties"


def source(relative):
    return run(["git", "show", f"{PUBLIC_SOURCE}:{relative}"], cwd=ROOT,
               capture_output=True, check=True, timeout=10).stdout


def dependency(relative, name, bindings):
    original = json.loads(source(relative))
    selected, = (item for item in original["dependencies"] if item["module"] == name)
    return {**selected, "bindings": {
        str(identifier): {"kind": kind, "name" if kind == "function" else "function": target}
        for identifier, (kind, target) in bindings.items()
    }}


def digest_check(e):
    sha_state, sha_start, sha_absorb, sha_finish = range(6000, 6004)
    expected_type, parse_approval, matches = range(6004, 6007)
    ty = {"record": sha_state}
    data = e.parameter("source", "byte_view")
    hex_input = e.parameter("approved", "byte_view")
    expected = e.local("expected_sha256", {"record": expected_type}, e.call(parse_approval, e.read(hex_input)))
    state = e.local("chaining_state", ty, e.call(sha_start))
    length = e.local("input_length", "size", e.length(e.read(data)))
    blocks_count = e.binary("size_shift_right", e.binary("size_add", e.read(length), e.size(63)), e.size(6))
    block = e.parameter("block", "size")
    start = e.local("start", "size", e.binary("size_multiply", e.read(block), e.size(64)))
    end = e.local("end", "size", e.binary("size_add", e.read(start), e.size(64)))
    clipped = e.node("if_value", condition=e.binary("size_less_than", e.read(length), e.read(end)),
                     when_true=e.read(length), when_false=e.read(end), returns="size")
    view = e.node("view_slice", view=e.read(data), start=e.read(start), end=clipped)
    update = e.put(state, e.call(sha_absorb, e.read(state), view))
    digest = e.node("for_range", index=block, start=e.size(0), end=blocks_count, body=e.block(start, end, update))
    good = e.call(matches, e.call(sha_finish, e.read(state)), e.read(expected))
    return e.function("approved_tile_sha256", [data, hex_input], "bool",
                      [expected, state, length, digest], good)


def checked_file(path, bytes_):
    with path.open("xb") as stream:
        stream.write(bytes_)


def warning(e, code):
    diagnostic = e.node("byte_buffer", name=code)
    content = e.node("append_text", buffer=diagnostic, text=json.dumps({"error": code}, separators=(",", ":")) + "\n")
    return [diagnostic, content, e.node("write_stream", buffer=diagnostic, stream="stderr")]


def process_tile(e, *, digest_binding, approved, layer, key, kind, native_import):
    source_buffer, status, save = 981, 20, 175
    result_record, status_field, length_field = 779, 777, 778
    typ = {"record": result_record}

    def new_buffer(name, limit):
        buffer = e.node("byte_buffer", name=name)
        fill = e.node("append_repeated_byte", buffer=buffer, value=e.integer(0), count=e.integer(limit))
        return buffer, fill

    def slice_result(buffer, result):
        length = e.get(e.read(result), length_field)
        return e.node("view_slice", view=e.node("buffer_view", buffer=buffer), start=e.size(0), end=length)

    def valid(result, limit):
        code = e.get(e.read(result), status_field)
        length = e.get(e.read(result), length_field)
        return e.both(e.binary("equal", code, e.integer(0)), e.size_at_most(length, e.size(limit)))

    def fail(result, reason):
        code = e.get(e.read(result), status_field)
        failed = e.node("if_value", condition=e.binary("equal", code, e.integer(0)), returns="i32",
                        when_true=e.integer(65), when_false=e.get(e.read(result), status_field))
        return [*warning(e, reason), e.put(status, failed)]

    expanded, expand_fill = new_buffer("expanded_tile", TILE_LIMIT)
    raw_view = e.node("buffer_view", buffer=source_buffer)
    expand_out = e.node("buffer_view", buffer=expanded, writable=True)
    expanded_state = e.local("expanded", typ, e.node("unsafe_c_call", **{
        "import": 780, "args": [raw_view, expand_out],
    }))

    report, report_fill = new_buffer("attribute_report", REPORT_LIMIT)
    report_out = e.node("buffer_view", buffer=report, writable=True)
    attributes = e.node("unsafe_c_call", **{"import": native_import, "args": [
        slice_result(expanded, expanded_state), e.read(layer), e.read(key), e.read(kind), report_out,
    ]})
    result = e.local("attribute_result", typ, attributes)
    truncate = e.node("truncate_bytes", buffer=report, length=e.get(e.read(result), length_field))
    validate_text = e.call(6007, e.node("buffer_view", buffer=report))
    e.replace(save, kind="save_bytes", buffer=report, path=1049, protect_inputs=[1050], regular_destination=True)
    checked_utf8 = e.when(validate_text, [save], [*warning(e, "invalid_report_utf8"), e.put(status, e.integer(65))])
    inspected = e.when(valid(result, REPORT_LIMIT), [truncate, checked_utf8],
                       fail(result, "invalid_mvt_properties"))
    inflated = e.when(valid(expanded_state, TILE_LIMIT), [report, report_fill, result, inspected],
                      fail(expanded_state, "invalid_mvt_gzip"))
    verify_hash = e.call(digest_binding, e.node("buffer_view", buffer=source_buffer), e.read(approved))
    good_names = e.both(e.call(6007, e.read(layer)), e.call(6007, e.read(key)), e.call(6007, e.read(kind)))
    validate_request = e.when(good_names, [expanded, expand_fill, expanded_state, inflated],
                              [*warning(e, "invalid_query_utf8"), e.put(status, e.integer(65))])
    return e.when(verify_hash, [validate_request], [*warning(e, "tile_hash_mismatch"), e.put(status, e.integer(65))])


def requirements(e):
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
        e.node("requirement", statement=statement, targets=[276], retained=True,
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


def component(pins):
    baseline = source("apps/pmtiles-tile/tile.component.json")
    if sha256(baseline).hexdigest() != PNG_APP_SHA:
        raise ValueError("the vector component requires the fixed PNG program")
    original = json.loads(baseline)
    nodes = {int(key): node for key, node in original["nodes"].items()}

    e = Edits(next_id=max(nodes) + 1)
    # The PNG-only transform and fixtures belong to the original component.
    for identifier in (*range(994, 1049), *range(1051, 1061)):
        e.requests.append({"op": "remove", "id": identifier})
    for identifier, node in nodes.items():
        if node["kind"] == "requirement" and identifier != 278:
            e.requests.append({"op": "remove", "id": identifier})
    e.replace(313, kind="i32", value=2)
    e.replace(318, kind="i32", value=1)
    e.replace(351, **(nodes[351] | {"name": "read_pmtiles_mvt_header"}))
    for identifier in (423, 783, 802):
        e.replace(identifier, **(nodes[identifier] | {"value": MVT_DECODED_CAPACITY}))

    fields = ("approved_sha256", "layer", "attribute", "expected_kind")
    arguments = [e.parameter(name, "byte_view") for name in fields]
    inner = [e.parameter(name, "byte_view") for name in fields]
    e.replace(276, **(nodes[276] | {"params": nodes[276]["params"] + arguments}))
    e.replace(822, **(nodes[822] | {"params": nodes[822]["params"] + inner}))
    e.replace(972, **(nodes[972] | {"args": nodes[972]["args"] + [e.read(parameter) for parameter in arguments]}))
    e.replace(277, **(nodes[277] | {"help": f"Usage: {NAME} INPUT OUTPUT Z X Y SHA256 LAYER KEY KIND\n"}))
    parser = e.node("native_archive", name="bounded vtzero attribute parser", targets=pins)
    imported = e.node("c_import", symbol=PROPERTIES, archive={"dependency": parser},
                      signature={"params": ["const_u8_bytes"] * 4 + ["mutable_u8_bytes"], "returns": "i32"},
                      result={"record": 779, "returned": 777, "lengths": [{"parameter": 4, "field": 778}]})
    # Save only after the original archive scope has closed and the projection has succeeded.
    digest_binding = digest_check(e)
    process = process_tile(e, digest_binding=digest_binding, approved=inner[0], layer=inner[1], key=inner[2],
                           kind=inner[3], native_import=imported)
    e.replace(1064, kind="block", statements=[process])
    requirements(e)
    dependencies = [item for item in original["dependencies"] if item["module"] != "png"]
    dependencies.extend((
        dependency("apps/sha256-export/export.component.json", "sha256",
                   {6000: ("return_record", "sha256_start"), 6001: ("function", "sha256_start"),
                    6002: ("function", "sha256_absorb_block"), 6003: ("function", "sha256_finish")}),
        dependency("apps/sha256-export/export.component.json", "sha256_approval",
                   {6004: ("return_record", "parse_expected_digest"),
                    6005: ("function", "parse_expected_digest"), 6006: ("function", "digest_matches")}),
        dependency("apps/utf8-check/checker.component.json", "utf8", {6007: ("function", "valid_utf8")}),
    ))
    return e.component(dependencies=dependencies, nodes=nodes, entry=original["entry"])


def publish(compiler, pins, header, work):
    work.mkdir()
    spec = component(json.loads(pins.read_bytes()))
    component_path = work / "vector.component.json"
    checked_file(component_path, (json.dumps(spec, separators=(",", ":")) + "\n").encode())
    for snapshot in {item["source"]["snapshot"] for item in spec["dependencies"]}:
        checked_file(work / snapshot, source("stdlib/" + snapshot))
    checked_file(work / "attributes.h", header.read_bytes())
    graph = work / "vector.spg.json"
    reply, approval = call(compiler, graph, "apply", {"revision": 0, "edits": [
        {"op": "assemble_component", "component": component_path.name},
    ]})
    if reply["isError"]:
        raise ValueError(approval)
    nodes = json.loads(graph.read_bytes())["nodes"]
    archive, = (int(key) for key, node in nodes.items() if node["kind"] == "native_archive"
                and node.get("name") == "bounded vtzero attribute parser")
    reply, receipt = call(compiler, graph, "deliver", {
        "revision": approval["revision"], "edits": [{
            "op": "update_native_archive", "id": archive, "header": "attributes.h", "targets": json.loads(pins.read_bytes()),
        }], "output": NAME,
    })
    if reply["isError"]:
        raise ValueError(receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("compiler", "pins", "header", "work"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    print(json.dumps(publish(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
