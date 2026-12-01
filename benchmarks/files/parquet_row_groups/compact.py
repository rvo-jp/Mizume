"""Construct a bounded Thrift Compact reader using ordinary Mizume operations."""

from benchmarks.support import GraphEdits

STOP, TRUE, FALSE, BYTE, I16, I32, I64, DOUBLE, BINARY, LIST, SET, MAP, STRUCT, UUID = range(14)
BAD_CURSOR = (1 << 64) - 1
MAX_DEPTH = 32


class Edits(GraphEdits):
    def size(self, value):
        return self.node("size", value=str(value) if value >= 1 << 53 else value)

    def boolean(self, value):
        return self.node("bool", value=value)

    def parameter(self, name, ty):
        return self.node("parameter", name=name, ty=ty)

    def local(self, name, ty, value):
        return self.node("let", name=name, ty=ty, value=value)

    def block(self, *statements):
        return self.node("block", statements=list(statements))

    def when(self, condition, yes, no=()):
        return self.node("if", condition=condition, then_block=self.block(*yes), else_block=self.block(*no))

    def repeat(self, condition, *statements):
        return self.node("while", condition=condition, body=self.block(*statements))

    def put(self, binding, value):
        return self.node("set", binding=binding, value=value)

    def read_byte(self, data, pos):
        return self.node("view_byte", view=data, index=pos)

    def length(self, data):
        return self.node("view_len", view=data)

    def widen(self, value):
        return self.node("size_from_u32", value=value)

    def narrow(self, value):
        return self.node("size_low_i32", value=value)

    def call(self, function, *args):
        return self.node("call", function=function, args=list(args))

    def record(self, name, **members):
        fields = {key: self.node("record_field", name=key, ty=ty) for key, ty in members.items()}
        return self.node("record_type", name=name, fields=list(fields.values())), fields

    def value(self, record, fields, **values):
        assert fields.keys() == values.keys()
        return self.node("record_value", record=record, fields=[
            dict(field=field, value=values[key]) for key, field in fields.items()
        ])

    def get(self, value, field):
        return self.node("record_get", value=value, field=field)

    def function(self, name, params, returns, statements, result):
        return self.node("function", name=name, params=params, returns=returns,
                         body=self.block(*statements), result=result)

    def both(self, *conditions):
        first, *rest = conditions
        for condition in rest:
            first = self.binary("and", first, condition)
        return first

    def either(self, *conditions):
        first, *rest = conditions
        for condition in rest:
            first = self.binary("or", first, condition)
        return first

    def negate(self, condition):
        return self.node("if_value", condition=condition, when_true=self.boolean(False),
                         when_false=self.boolean(True), returns="bool")

    def size_at_most(self, left, right):
        return self.negate(self.binary("size_less_than", right, left))

    def choose(self, choices, otherwise=()):
        for condition, statements in reversed(choices):
            otherwise = (self.when(condition, statements, otherwise),)
        return otherwise

    def replace(self, target, **node):
        self.requests.append(dict(op="replace", id=target, node=node))


    def component(self, *, dependencies, nodes=None, entry=None):
        nodes = {} if nodes is None else dict(nodes)
        next_id = self.next_id - sum(edit["op"] == "insert" for edit in self.requests)
        for change in self.requests[1:]:
            match change["op"]:
                case "insert":
                    assert next_id not in nodes and next_id < ULEB_FUNCTION
                    nodes[next_id] = change["node"]
                    next_id += 1
                case "replace":
                    assert change["id"] in nodes
                    nodes[change["id"]] = change["node"]
                case "remove":
                    del nodes[change["id"]]
                case "set_entry":
                    entry = change["entry"]
                case invalid:
                    raise ValueError(invalid)
        return dict(format=1,nodes=nodes,dependencies=dependencies,entry=entry)


ULEB_FUNCTION, ULEB_WORD, ULEB_NEXT, ULEB_VALUE, ULEB_STATUS, ULEB_KIND, ULEB_SHORT, ULEB_LONG = range(20001, 20009)
ULEB_PIN = "0e0eb305d3c4f9264617dce9a176b326d6e1e44f0bc01da062fc4a8c8e490f03"


def uleb_dependency():
    name = "decode_uleb64"
    return dict(module="uleb128",
                source=dict(snapshot="numeric.spg.json", scope="module", sha256=ULEB_PIN),
                bindings={
                    ULEB_FUNCTION: dict(kind="function", name=name),
                    ULEB_WORD: dict(kind="return_record", function=name),
                    ULEB_NEXT: dict(kind="return_field", function=name, name="next"),
                    ULEB_VALUE: dict(kind="return_field", function=name, name="value"),
                    ULEB_STATUS: dict(kind="return_field", function=name, name="status"),
                    ULEB_KIND: dict(kind="return_choice", function=name, field="status"),
                    ULEB_SHORT: dict(kind="return_variant", function=name, field="status", name="decoded"),
                    ULEB_LONG: dict(kind="return_variant", function=name, field="status", name="noncanonical"),
                })


def varint(e, *, canonical=True):
    """Apply this format's accepted statuses to the shared typed decoder."""
    z, r, n = e.size, e.read, e.node
    record, fields = e.record("WireWord", cursor="size", word="size")
    data, start = e.parameter("data", "byte_view"), e.parameter("start", "size")
    wire = e.local("decoded", {"record": ULEB_WORD}, e.call(ULEB_FUNCTION, r(data), r(start)))

    def has(variant):
        return n("choice_is", value=e.get(r(wire), ULEB_STATUS), choice=ULEB_KIND, variant=variant)

    allowed = has(ULEB_SHORT)
    if not canonical:
        allowed = e.either(allowed, has(ULEB_LONG))
    accept = e.local("accepted", "bool", allowed)

    def take(field, fallback):
        return n("if_value", condition=r(accept), when_true=e.get(r(wire),field),
                 when_false=z(fallback),returns="size")

    result = e.value(record, fields, cursor=take(ULEB_NEXT,BAD_CURSOR), word=take(ULEB_VALUE,0))
    function = e.function("read_wire_word", [data, start], {"record": record}, [wire, accept], result)
    return function, record, fields


def recognized(e, kind):
    b, i, r = e.binary, e.integer, e.read
    return e.both(b("less_than", i(STOP), r(kind)), b("less_than", r(kind), i(UUID + 1)))


def valid_cursor(e, expression):
    return e.binary("size_less_than", expression, e.size(BAD_CURSOR))


def field_header(e, unsigned):
    b, z, i, r = e.binary, e.size, e.integer, e.read
    decode, var_type, var = unsigned
    record, fields = e.record("CompactField", cursor="size", kind="i32", identifier="i32")
    data, start = e.parameter("data", "byte_view"), e.parameter("start", "size")
    previous = e.parameter("previous", "i32")
    cursor = e.local("cursor", "size", z(BAD_CURSOR))
    kind = e.local("kind", "i32", i(STOP))
    identifier = e.local("identifier", "i32", r(previous))
    octet = e.local("field_byte", "i32", e.read_byte(r(data), r(start)))
    content = e.local("value_start", "size", b("size_add", r(start), z(1)))
    delta = e.local("delta", "i32", b("logical_shift_right", r(octet), i(4)))
    wide_id = e.local("wide_identifier", {"record": var_type}, e.call(decode, r(data), r(content)))
    raw_id = e.local("wire_identifier", "size", e.get(r(wide_id), var["word"]))
    signed = e.narrow(b("size_shift_right", r(raw_id), z(1)))
    neg = b("equal", b("bit_and", e.narrow(r(raw_id)), i(1)), i(1))
    long_id = [
        wide_id, raw_id,
        e.when(e.both(valid_cursor(e, e.get(r(wide_id), var["cursor"])),
                      b("size_less_than", r(raw_id), z(1 << 16))), [
            e.put(identifier, signed),
            e.when(neg, [e.put(identifier, b("subtract", i(-1), r(identifier)))]),
            e.put(cursor, e.get(r(wide_id), var["cursor"])),
        ]),
    ]
    short_id = [
        e.put(identifier, b("add", r(previous), r(delta))),
        e.when(b("less_than", r(identifier), i(1 << 15)), [e.put(cursor, r(content))]),
    ]
    read_one = [
        octet, content, e.put(kind, b("bit_and", r(octet), i(15))),
        e.when(b("equal", r(octet), i(STOP)), [e.put(cursor, r(content))], [
            e.when(recognized(e, kind), [
                delta, e.when(b("equal", r(delta), i(0)), long_id, short_id),
            ]),
        ]),
    ]
    result = e.value(record, fields, cursor=r(cursor), kind=r(kind), identifier=r(identifier))
    function = e.function("compact_field_header", [data, start, previous], {"record": record},
                          [cursor, kind, identifier,
                           e.when(b("size_less_than", r(start), e.length(r(data))), read_one)], result)
    return function, record, fields


def collection_header(e, unsigned):
    b, z, i, r = e.binary, e.size, e.integer, e.read
    decode, var_type, var = unsigned
    record, fields = e.record("CompactCollection", cursor="size", kind="i32", count="size")
    data, start = e.parameter("data", "byte_view"), e.parameter("start", "size")
    cursor = e.local("cursor", "size", z(BAD_CURSOR))
    kind = e.local("kind", "i32", i(STOP))
    count = e.local("count", "size", z(0))
    length = e.local("extent", "size", e.length(r(data)))
    octet = e.local("collection_byte", "i32", e.read_byte(r(data), r(start)))
    content = e.local("elements_start", "size", b("size_add", r(start), z(1)))
    expanded = e.local("extended_size", {"record": var_type}, e.call(decode, r(data), r(content)))
    in_bounds = b("size_less_than", r(start), r(length))
    counted = b("size_equal", r(count), z(15))
    minimum_fits = e.both(valid_cursor(e, r(cursor)),
                         e.size_at_most(r(count), b("size_subtract", r(length), r(cursor))))
    read_head = [
        octet, content, e.put(kind, b("bit_and", r(octet), i(15))),
        e.put(count, e.widen(b("logical_shift_right", r(octet), i(4)))),
        e.when(counted, [expanded, e.put(count, e.get(r(expanded), var["word"])),
                         e.put(cursor, e.get(r(expanded), var["cursor"]))],
               [e.put(cursor, r(content))]),
        e.when(e.both(recognized(e, kind), minimum_fits), [], [e.put(cursor, z(BAD_CURSOR))]),
    ]
    result = e.value(record, fields, cursor=r(cursor), kind=r(kind), count=r(count))
    function = e.function("compact_collection_header", [data, start], {"record": record},
                          [cursor, kind, count, length, e.when(in_bounds, read_head)], result)
    return function, record, fields


def skip_value(e, unsigned, field, collection):
    """Advance over one value. Each recursive call descends with less depth."""
    b, z, i, r = e.binary, e.size, e.integer, e.read
    decode, var_type, var = unsigned
    field_head, field_type, ref = field
    collection_head, collection_type, elems = collection
    data, start = e.parameter("data", "byte_view"), e.parameter("start", "size")
    kind, depth = e.parameter("kind", "i32"), e.parameter("depth", "i32")
    embedded = e.parameter("field_boolean", "bool")
    ptr = e.local("cursor", "size", z(BAD_CURSOR))
    span = e.local("extent", "size", e.length(r(data)))
    # Reserve the function ID so the value cases can call the same decoder.
    body = e.block()
    answer = r(ptr)
    skip = e.node("function", name="skip_compact_value", params=[data, start, kind, depth, embedded],
                  returns="size", body=body, result=answer)

    def descend(pos, value_type, field_boolean):
        return e.call(skip, r(data), pos, value_type, b("subtract", r(depth), i(1)), field_boolean)

    def is_kind(value):
        return b("equal", r(kind), i(value))

    def fixed(width):
        room = b("size_subtract", r(span), r(start))
        return [e.when(b("size_less_than", room, z(width)), [],
                       [e.put(ptr, b("size_add", r(start), z(width)))])]

    def sized_integer(ty):
        number = e.local("encoded_number", {"record": var_type}, e.call(decode, r(data), r(start)))
        width = {I16: 16, I32: 32, I64: 64}[ty]
        guard = valid_cursor(e, e.get(r(number), var["cursor"]))
        if width < 64:
            guard = e.both(guard, b("size_less_than", e.get(r(number), var["word"]), z(1 << width)))
        return [number, e.when(guard, [e.put(ptr, e.get(r(number), var["cursor"]))])]

    length = e.local("encoded_length", {"record": var_type}, e.call(decode, r(data), r(start)))
    payload = e.local("length_value", "size", e.get(r(length), var["word"]))
    content = e.local("payload_start", "size", e.get(r(length), var["cursor"]))
    fits = e.both(valid_cursor(e, r(content)),
                 e.size_at_most(r(payload), b("size_subtract", r(span), r(content))))
    binary = [length, payload, content,
              e.when(fits, [e.put(ptr, b("size_add", r(content), r(payload)))])]

    byte = e.local("boolean_byte", "i32", e.read_byte(r(data), r(start)))
    proper_bool = e.either(b("equal", r(byte), i(TRUE)), b("equal", r(byte), i(FALSE)))
    boolean = [e.when(r(embedded), [e.put(ptr, r(start))], [
        e.when(b("size_less_than", r(start), r(span)), [byte, e.when(proper_bool, fixed(1))]),
    ])]

    list_header = e.local("items", {"record": collection_type}, e.call(collection_head, r(data), r(start)))
    remaining = e.local("remaining", "size", e.get(r(list_header), elems["count"]))
    element = e.get(r(list_header), elems["kind"])
    list_loop = [
        list_header, remaining, e.put(ptr, e.get(r(list_header), elems["cursor"])),
        e.repeat(e.both(valid_cursor(e, r(ptr)), b("size_less_than", z(0), r(remaining))),
                 e.put(ptr, descend(r(ptr), element, e.boolean(False))),
                 e.put(remaining, b("size_subtract", r(remaining), z(1)))),
    ]

    map_header = e.local("map_count", {"record": var_type}, e.call(decode, r(data), r(start)))
    pairs = e.local("pairs", "size", e.get(r(map_header), var["word"]))
    mask_offset = e.local("types_at", "size", e.get(r(map_header), var["cursor"]))
    mask = e.local("types", "i32", e.read_byte(r(data), r(mask_offset)))
    key_type = e.local("key_type", "i32", b("logical_shift_right", r(mask), i(4)))
    data_type = e.local("value_type", "i32", b("bit_and", r(mask), i(15)))
    # Each key and value needs at least one byte, so the input also bounds work.
    map_room = b("size_subtract", r(span), b("size_add", r(mask_offset), z(1)))
    too_many = b("size_less_than", b("size_shift_right", map_room, z(1)), r(pairs))
    map_entries = [
        mask, key_type, data_type,
        e.when(e.both(recognized(e, key_type), recognized(e, data_type)), [
            e.put(ptr, b("size_add", r(mask_offset), z(1))),
            e.repeat(e.both(valid_cursor(e, r(ptr)), b("size_less_than", z(0), r(pairs))),
                     e.put(ptr, descend(r(ptr), r(key_type), e.boolean(False))),
                     e.when(valid_cursor(e, r(ptr)),
                            [e.put(ptr, descend(r(ptr), r(data_type), e.boolean(False)))]),
                     e.put(pairs, b("size_subtract", r(pairs), z(1)))),
        ]),
    ]
    map_loop = [
        map_header, pairs, mask_offset,
        e.when(valid_cursor(e, r(mask_offset)), [
            e.when(b("size_equal", r(pairs), z(0)), [e.put(ptr, r(mask_offset))], [
                e.when(e.both(b("size_less_than", r(mask_offset), r(span)), e.negate(too_many)), map_entries),
            ]),
        ]),
    ]

    prior = e.local("previous_id", "i32", i(0))
    active = e.local("inside_struct", "bool", e.boolean(True))
    header = e.local("member", {"record": field_type}, e.call(field_head, r(data), r(ptr), r(prior)))
    struct_loop = [
        prior, active, e.put(ptr, r(start)),
        e.repeat(e.both(r(active), valid_cursor(e, r(ptr))), header,
                 e.put(ptr, e.get(r(header), ref["cursor"])),
                 e.when(b("equal", e.get(r(header), ref["kind"]), i(STOP)), [e.put(active, e.boolean(False))], [
                     e.put(prior, e.get(r(header), ref["identifier"])),
                     e.when(valid_cursor(e, r(ptr)),
                            [e.put(ptr, descend(r(ptr), e.get(r(header), ref["kind"]), e.boolean(True)))]),
                 ])),
    ]

    branches = [
        (e.either(is_kind(TRUE), is_kind(FALSE)), boolean),
        (is_kind(BYTE), fixed(1)),
        *((is_kind(integer), sized_integer(integer)) for integer in (I16, I32, I64)),
        (is_kind(DOUBLE), fixed(8)),
        (is_kind(BINARY), binary),
        (e.either(is_kind(LIST), is_kind(SET)), list_loop),
        (is_kind(MAP), map_loop),
        (is_kind(STRUCT), struct_loop),
        (is_kind(UUID), fixed(16)),
    ]
    guarded = e.when(e.both(b("less_than", i(0), r(depth)),
                            b("size_less_than", r(start), b("size_add", r(span), z(1)))),
                     e.choose(branches))
    e.replace(body, kind="block", statements=[ptr, span, guarded])
    return skip
