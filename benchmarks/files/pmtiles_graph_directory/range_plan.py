"""Construct the PMTiles traversal state shared with an approved range provider."""

from benchmarks.files.pmtiles_graph_directory.directory import (
    CAPACITY, EXCLUSIVE_TILE_LIMIT, read_word, store_words,
)

HEADER_BYTES = 127
FIRST_WINDOW = 16384
MAX_DIRECTORIES = 4
MAX_TILE_BYTES = 2 << 20
DIRECTORY_DEPTH_LIMIT = 68
ROOT_BEYOND_WINDOW = 69
STATE_FIELDS = ("tile_id", "extent", "leaf_start", "leaf_width", "tile_start",
                "tile_width", "request_offset", "request_size", "depth", "phase")
STATE_SIZE = len(STATE_FIELDS) * 8


def words(e, view, fields):
    return {name: e.local(name, "size", read_word(e, view, index * 8))
            for index, name in enumerate(fields)}


def fits(e, start, length, extent):
    r, b = e.read, e.binary
    return e.both(e.size_at_most(r(start), r(extent)),
                  e.size_at_most(r(length), b("size_subtract", r(extent), r(start))))


def start_plan(e, parsed):
    check_header, record, keys = parsed
    r, z, b = e.read, e.size, e.binary
    first = e.parameter("first_window", "byte_view")
    extent = e.parameter("extent", "size")
    tile = e.parameter("tile_id", "size")
    first_size = e.parameter("requested_first_width", "size")
    output = e.parameter("plan", "byte_output")
    status = e.local("status", "i32", e.integer(65))
    received = e.local("received", "size", e.length(r(first)))
    profile = e.node("if_value", condition=b("size_less_than", r(extent), z(FIRST_WINDOW)),
                     when_true=r(extent), when_false=z(FIRST_WINDOW), returns="size")
    root_window = e.local("root_window_width", "size", profile)
    usable = e.both(e.size_at_most(z(HEADER_BYTES), r(root_window)),
                    b("size_equal", r(received), r(first_size)),
                    b("size_less_than", r(tile), z(EXCLUSIVE_TILE_LIMIT)),
                    e.either(b("size_equal", r(first_size), r(root_window)),
                             b("size_equal", r(first_size), z(HEADER_BYTES))),
                    b("size_equal", e.length(r(output)), z(STATE_SIZE)))
    header = e.node("view_slice", view=r(first), start=z(0), end=z(HEADER_BYTES))
    sections = e.local("sections", {"record": record}, e.call(check_header, header))
    borrowed = {"request_offset": "root_start", "request_size": "root_width", "leaf_start": "leaf_start",
                "leaf_width": "leaf_width", "tile_start": "tile_start", "tile_width": "tile_width"}
    fields = {name: e.local(name, "size", e.get(r(sections), keys[key])) for name, key in borrowed.items()}
    root = fields["request_offset"]
    root_size = fields["request_size"]
    root_in_window = e.both(e.size_at_most(z(HEADER_BYTES), r(root)),
                            b("size_less_than", z(0), r(root_size)),
                            fits(e, root, root_size, root_window))
    bounded_sections = e.both(fits(e, fields["leaf_start"], fields["leaf_width"], extent),
                             fits(e, fields["tile_start"], fields["tile_width"], extent))
    depth = e.local("root_depth", "size", z(0))
    phase = e.local("directory_required", "size", z(1))
    values = dict(fields, tile_id=tile, extent=extent, depth=depth, phase=phase)
    committed = [depth, phase, *store_words(e, output, [values[key] for key in STATE_FIELDS]), e.put(status, e.integer(1))]
    root_checked = e.when(root_in_window, committed, [e.put(status, e.integer(ROOT_BEYOND_WINDOW))])
    publish = e.when(e.get(r(sections), keys["valid"]), [*fields.values(), e.when(bounded_sections, [root_checked])])
    body = [status, received, root_window, e.when(usable, [sections, publish])]
    return e.function("open_pmtiles_range_plan", [first, extent, tile, first_size, output], "i32", body, r(status))


def advance_plan(e, parsed):
    pick, record, fields = parsed
    r, z, i, b = e.read, e.size, e.integer, e.binary
    decoded = e.parameter("directory_bytes", "byte_view")
    previous = e.parameter("current_plan", "byte_view")
    delivered_offset = e.parameter("response_offset", "size")
    delivered_width = e.parameter("compressed_response_width", "size")
    output = e.parameter("next_plan", "byte_output")
    status = e.local("status", "i32", i(65))
    full = e.both(b("size_equal", e.length(r(previous)), z(STATE_SIZE)),
                  b("size_equal", e.length(r(output)), z(STATE_SIZE)))
    previous_fields = words(e, lambda: r(previous), STATE_FIELDS)
    old_depth = previous_fields["depth"]
    visit = e.both(
        b("size_equal", r(previous_fields["phase"]), z(1)),
        b("size_equal", r(previous_fields["request_offset"]), r(delivered_offset)),
        b("size_equal", r(previous_fields["request_size"]), r(delivered_width)),
        b("size_less_than", r(old_depth), z(MAX_DIRECTORIES)),
        fits(e, previous_fields["leaf_start"], previous_fields["leaf_width"], previous_fields["extent"]),
        fits(e, previous_fields["tile_start"], previous_fields["tile_width"], previous_fields["extent"]),
    )

    selection = e.local("selection", {"record": record}, e.call(
        pick, r(decoded), r(previous_fields["tile_id"]), r(previous_fields["leaf_width"]),
        r(previous_fields["tile_width"]),
    ))
    observed = e.local("directory_result", "i32", e.get(r(selection), fields["status"]))
    relative = e.local("relative_offset", "size", e.get(r(selection), fields["offset"]))
    width = e.local("selected_width", "size", e.get(r(selection), fields["width"]))
    is_leaf = e.local("is_leaf", "bool", b("equal", r(observed), i(1)))
    depth = e.local("next_depth", "size", b("size_add", r(old_depth), z(1)))
    depth_exceeded = e.both(r(is_leaf), e.negate(b("size_less_than", r(depth), z(MAX_DIRECTORIES))))
    leaf_ok = e.size_at_most(r(width), z(CAPACITY))
    tile_ok = e.size_at_most(r(width), z(MAX_TILE_BYTES))
    allowed = e.both(
        b("size_less_than", z(0), r(width)),
        e.node("if_value", condition=r(is_leaf), when_true=leaf_ok, when_false=tile_ok, returns="bool"),
    )
    section = e.node("if_value", condition=r(is_leaf), when_true=r(previous_fields["leaf_start"]),
                     when_false=r(previous_fields["tile_start"]), returns="size")
    start = e.local("next_offset", "size", b("size_add", section, r(relative)))
    phase = e.local("next_phase", "size", e.widen(r(observed)))
    values = dict(previous_fields, request_offset=start, request_size=width, depth=depth, phase=phase)
    publish = e.when(allowed, [start, phase, *store_words(e, output, [values[key] for key in STATE_FIELDS]), e.put(status, r(observed))])
    limit = e.when(depth_exceeded, [e.put(status, i(DIRECTORY_DEPTH_LIMIT))], [publish])
    use = e.when(b("less_than", r(observed), i(2)), [relative, width, is_leaf, depth, limit],
                 [e.put(status, r(observed))])
    body = [status, e.when(full, [*previous_fields.values(), e.when(visit, [selection, observed, use])])]
    return e.function("advance_pmtiles_range_plan", [decoded, previous, delivered_offset, delivered_width, output], "i32", body, r(status))
