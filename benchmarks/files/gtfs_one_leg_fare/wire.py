"""The ordered byte fields exchanged by the fare component and its hosts."""
from hashlib import sha256
import json
from struct import Struct

from benchmarks.files.pmtiles_graph_directory.directory import store_words


DEFAULT_SCHEMA = {
    "byte_order": "little",
    "unclassified_area": 0,
    "highest_area_bit": 63,
    "records": {
        "Rule": [["from_area", 4], ["to_area", 4], ["fare_product", 4], ["leg_group", 4]],
        "Offer": [["offer_product", 4], ["offer_media", 4], ["amount_start", 4], ["amount_length", 4]],
        "Quote": [["product", 8], ["leg_group", 8], ["cents", 8]],
    },
}


def encode_schema(schema):
    return json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()


def identity(schema):
    return sha256(encode_schema(schema)).hexdigest()


def symbol(schema):
    return "quote_fare_" + identity(schema)[:32]


def reordered_schema():
    schema = json.loads(encode_schema(DEFAULT_SCHEMA))
    first, second, *others = schema["records"]["Rule"]
    schema["records"]["Rule"] = [second, first, *others]
    return schema


def read_schema(path):
    schema = json.loads(path.read_bytes())
    if schema not in (DEFAULT_SCHEMA, reordered_schema()):
        raise ValueError("unrecognized fare wire declaration")
    return schema


def members(schema, record):
    return schema["records"][record]


def row_struct(schema, record):
    return Struct("<" + "".join({4: "I", 8: "Q"}[width] for _, width in members(schema, record)))


def pack(schema, record, **values):
    fields = [name for name, _ in members(schema, record)]
    if values.keys() != set(fields):
        raise ValueError(f"unexpected fields of {record}")
    return row_struct(schema, record).pack(*(values[name] for name in fields))


def unpack(schema, record, data):
    fields = [name for name, _ in members(schema, record)]
    return dict(zip(fields, row_struct(schema, record).unpack(data), strict=True))


def graph_fields(edits, schema, record, view, start):
    offset = 0
    values = {}
    for name, width in members(schema, record):
        if width != 4:
            raise ValueError("fare inputs use four-byte words")
        position = edits.binary("size_add", edits.read(start), edits.size(offset))
        word = edits.node("view_u32_le", view=edits.read(view), index=position, on_short=0)
        values[name] = edits.local(name, "size", edits.widen(word))
        offset += width
    return values


def graph_output(edits, schema, output, **bindings):
    fields = members(schema, "Quote")
    if any(width != 8 for _, width in fields):
        raise ValueError("fare results use eight-byte words")
    return store_words(edits, output, [bindings[name] for name, _ in fields])


def cpp_header(schema):
    return "\n".join([
        '#pragma once',
        '#include "fare.h"',
        '#include <cstdint>',
        '#include <vector>',
        '',
        'namespace fare_wire {',
        f'inline constexpr auto quote = &{symbol(schema)};',
        '',
        'inline void write_word(std::vector<uint8_t> &data, uint32_t word) {',
        '    for (unsigned byte = 0; byte < 4; ++byte) {',
        '        data.push_back(static_cast<uint8_t>(word >> (8 * byte)));',
        '    }',
        '}',
        '',
        'inline uint64_t read_word(const uint8_t *data) {',
        '    uint64_t word = 0;',
        '    for (unsigned byte = 0; byte < 8; ++byte) {',
        '        word |= uint64_t{data[byte]} << (8 * byte);',
        '    }',
        '    return word;',
        '}',
        '',
        *cpp_records(schema),
        '}',
        '',
    ])


def cpp_records(schema):
    for record in ("Rule", "Offer"):
        fields = members(schema, record)
        if any(width != 4 for _, width in fields):
            raise ValueError("fare inputs use four-byte words")
        yield f"struct {record} {{"
        for name, _ in sorted(fields):
            yield f"    uint32_t {name};"
        yield "};"
        yield f"inline void encode(std::vector<uint8_t> &data, const {record} &record) {{"
        for name, _ in fields:
            yield f"    write_word(data, record.{name});"
        yield "}"
        yield ""
    fields = members(schema, "Quote")
    yield "struct Quote {"
    for name, _ in sorted(fields):
        yield f"    uint64_t {name};"
    yield "};"
    yield f'inline constexpr auto quote_bytes = {row_struct(schema, "Quote").size};'
    yield "inline Quote decode(const uint8_t *data) {"
    yield "    Quote quote{};"
    offset = 0
    for name, width in fields:
        if width != 8:
            raise ValueError("fare results use eight-byte words")
        yield f"    quote.{name} = read_word(data + {offset});"
        offset += width
    yield "    return quote;"
    yield "}"
