"""Use approved modules and construct the exceptions of the native MVT profile."""
from hashlib import sha256
import json
from subprocess import run

from benchmarks.support import ROOT

PUBLIC_SOURCE = "9220d147283be39b2f44a4409a59416b24fb2397"
PROPERTIES = "mizume_mvt_properties"
REPORT_LIMIT = 4 << 20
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


def warning(e, code):
    diagnostic = e.node("byte_buffer", name=code)
    content = e.node("append_text", buffer=diagnostic, text=json.dumps({"error": code}, separators=(",", ":")) + "\n")
    return [diagnostic, content, e.node("write_stream", buffer=diagnostic, stream="stderr")]
