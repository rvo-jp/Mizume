"""Construct a bounded, packed-column PMTiles directory selector."""

from benchmarks.files.parquet_row_groups.compact import BAD_CURSOR, valid_cursor, varint

CAPACITY = 128 * 1024
MVT_DECODED_CAPACITY = 512 * 1024
MAX_U32 = (1 << 32) - 1
EXCLUSIVE_TILE_LIMIT = ((1 << 64) - 1) // 3


SECTION_FIELDS = ("root_start", "root_width", "leaf_start", "leaf_width", "tile_start", "tile_width")


def read_word(e, view, position):
    def part(offset):
        return e.widen(e.node("view_u32_le", view=view(), index=e.size(offset), on_short=0))

    return e.binary("size_add", part(position), e.binary("size_multiply", part(position + 4), e.size(1 << 32)))


def store_words(e, output, values):
    statements = []
    for slot, value in enumerate(values):
        index = e.parameter("byte", "size")
        shift = e.binary("size_multiply", e.read(index), e.size(8))
        byte = e.narrow(e.binary("size_shift_right", e.read(value), shift))
        destination = e.binary("size_add", e.read(index), e.size(slot * 8))
        write = e.node("view_write_byte", view=e.read(output), index=destination,
                       value=e.binary("bit_and", byte, e.integer(255)))
        statements.append(e.node("for_range", index=index, start=e.size(0), end=e.size(8),
                                 body=e.block(e.node("discard", value=write))))
    return statements


def parsed_header(e, *, vector=False):
    z, i, r, n, b = e.size, e.integer, e.read, e.node, e.binary
    data = e.parameter("header", "byte_view")
    record, fields = e.record("PmtilesSections", valid="bool", **dict.fromkeys(SECTION_FIELDS, "size"))
    magic = n("byte_view_literal", bytes=list(b"PMTiles\x03"))
    prefix = n("view_slice", view=r(data), start=z(0), end=z(8))
    tile_encoding = ((98, 2), (99, 1)) if vector else ((98, 1), (99, 2))
    shape = e.both(b("size_equal", e.length(r(data)), z(127)),
                   n("view_equal", left=prefix, right=magic),
                   *(b("equal", e.read_byte(r(data), z(at)), i(value))
                     for at, value in ((97, 2), *tile_encoding)))
    offsets = (8, 16, 40, 48, 56, 64)
    good = e.value(record, fields, valid=e.boolean(True),
                   **{name: read_word(e, lambda: r(data), offset)
                      for name, offset in zip(SECTION_FIELDS, offsets, strict=True)})
    bad = e.value(record, fields, valid=e.boolean(False), **{name: z(0) for name in SECTION_FIELDS})
    result = n("if_value", condition=shape, when_true=good, when_false=bad, returns={"record": record})
    name = "parse_pmtiles_mvt_gzip_header" if vector else "parse_pmtiles_png_header"
    return e.function(name, [data], {"record": record}, [], result), record, fields


def header(e, parsed=None, *, vector=False):
    """Project the typed sections onto the original fixed-width C output."""
    parse, record, fields = parsed_header(e, vector=vector) if parsed is None else parsed
    data, output = e.parameter("header", "byte_view"), e.parameter("sections_output", "byte_output")
    state = e.local("sections", {"record": record}, e.call(parse, e.read(data)))
    status = e.local("status", "i32", e.integer(65))
    statements = [e.local(key, "size", e.get(e.read(state), fields[key])) for key in SECTION_FIELDS]
    publish = e.when(e.both(e.get(e.read(state), fields["valid"]),
                            e.binary("size_equal", e.length(e.read(output)), e.size(48))),
                     [*statements, *store_words(e, output, statements), e.put(status, e.integer(0))])
    name = "read_pmtiles_mvt_gzip_header" if vector else "read_pmtiles_png_header"
    return e.function(name, [data, output], "i32", [state, status, publish], e.read(status))


def advance_words(e, decode, var_type, member):
    b, z, r = e.binary, e.size, e.read
    data=e.parameter("directory","byte_view")
    start,count=e.parameter("start","size"),e.parameter("count","size")
    cursor=e.local("cursor","size",r(start))
    left=e.local("left","size",r(count))
    encoded=e.local("ignored",{"record":var_type},e.call(decode,r(data),r(cursor)))
    skip=e.repeat(e.both(valid_cursor(e,r(cursor)),b("size_less_than",z(0),r(left))),
                  encoded,e.put(cursor,e.get(r(encoded),member)),
                  e.put(left,b("size_subtract",r(left),z(1))))
    return e.function("advance_directory_words",[data,start,count],"size",[cursor,left,skip],r(cursor))


def directory_selection(e, *, decoded_capacity=CAPACITY):
    """Read all entries before exposing the selected range or reporting absence."""
    b, z, i, r, n = e.binary, e.size, e.integer, e.read, e.node
    decode, var_type, fields=varint(e,canonical=False)
    advance=advance_words(e,decode,var_type,fields["cursor"])

    data=e.parameter("directory","byte_view")
    sought=e.parameter("tile_id","size")
    leaf_bound,tile_bound=e.parameter("leaf_bytes","size"),e.parameter("tile_bytes","size")
    result_ty, result_fields = e.record("PmtilesSelection", status="i32", offset="size", width="size")
    length=e.local("extent","size",e.length(r(data)))
    status=e.local("status","i32",i(65))
    final_offset=e.local("final_offset","size",z(0))
    final_width=e.local("final_width","size",z(0))
    shape=e.both(e.size_at_most(r(length),z(decoded_capacity)),
                 b("size_less_than",r(sought),z(EXCLUSIVE_TILE_LIMIT)))

    def load(cursor, name):
        return e.local(name,{"record":var_type},e.call(decode,r(data),cursor))

    def value(encoded):
        return e.get(r(encoded),fields["word"])

    def next_pos(encoded):
        return e.get(r(encoded),fields["cursor"])

    first=load(z(0),"entry_count")
    count=e.local("entries","size",value(first))
    ids=e.local("id_cursor","size",next_pos(first))
    possible=e.both(valid_cursor(e,r(ids)),b("size_less_than",z(0),r(count)),
                    e.size_at_most(r(count),b("size_shift_right",b("size_subtract",r(length),r(ids)),z(2))))
    runs=e.local("run_cursor","size",e.call(advance,r(data),r(ids),r(count)))
    lengths=e.local("length_cursor","size",e.call(advance,r(data),r(runs),r(count)))
    offsets=e.local("offset_cursor","size",e.call(advance,r(data),r(lengths),r(count)))
    row=e.local("entry_index","size",z(0))
    good=e.local("well_formed","bool",valid_cursor(e,r(offsets)))
    previous_id=e.local("previous_id","size",z(0))
    previous_end=e.local("previous_tile_end","size",z(0))
    previous_blob_end=e.local("previous_blob_end","size",z(0))
    chosen=e.local("answer","i32",i(67))
    chosen_pos=e.local("chosen_position","size",z(0))
    chosen_size=e.local("chosen_width","size",z(0))

    delta_wire,run_wire,length_wire,offset_wire=[
        load(r(cursor),name) for cursor,name in (
            (ids,"id_delta"),(runs,"run"),
            (lengths,"width"),(offsets,"offset_code"),
        )
    ]
    advance_cursors=[e.put(cursor,next_pos(wire)) for cursor,wire in
                     zip((ids,runs,lengths,offsets),(delta_wire,run_wire,length_wire,offset_wire),strict=True)]
    readable=e.both(*(valid_cursor(e,r(cursor)) for cursor in (ids,runs,lengths,offsets)))
    delta=e.local("delta","size",value(delta_wire))
    run=e.local("run_length","size",value(run_wire))
    width=e.local("width_value","size",value(length_wire))
    code=e.local("offset_code_value","size",value(offset_wire))
    positive_delta=e.either(b("size_equal",r(row),z(0)),b("size_less_than",z(0),r(delta)))
    legal_delta=e.size_at_most(r(delta),b("size_subtract",z(EXCLUSIVE_TILE_LIMIT-1),r(previous_id)))
    legal_encode=e.either(b("size_less_than",z(0),r(row)),b("size_less_than",z(0),r(code)))
    widths=e.both(b("size_less_than",z(0),r(width)),e.size_at_most(r(width),z(MAX_U32)),
                  e.size_at_most(r(run),z(MAX_U32)))
    current=e.local("tile_or_child_id","size",b("size_add",r(previous_id),r(delta)))
    relative=e.local("relative_offset","size",n("if_value",
        condition=b("size_equal",r(code),z(0)),when_true=r(previous_blob_end),
        when_false=b("size_subtract",r(code),z(1)),returns="size"))
    leaf=e.local("go_to_leaf","bool",b("size_equal",r(run),z(0)))
    bound=e.local("section_extent","size",n("if_value",condition=r(leaf),when_true=r(leaf_bound),
                                          when_false=r(tile_bound),returns="size"))
    complete_span=e.both(e.size_at_most(r(relative),r(bound)),
                         e.size_at_most(r(width),b("size_subtract",r(bound),r(relative))))
    valid_coverage=e.both(e.size_at_most(r(previous_end),r(current)),
                          e.size_at_most(r(run),b("size_subtract",z(EXCLUSIVE_TILE_LIMIT),r(current))))
    in_run=b("size_less_than",b("size_subtract",r(sought),r(current)),r(run))
    same_or_earlier=e.size_at_most(r(current),r(sought))
    use=[e.put(chosen_pos,r(relative)),e.put(chosen_size,r(width)),
         e.put(chosen,n("if_value",condition=r(leaf),when_true=i(1),when_false=i(0),returns="i32"))]
    select=e.when(same_or_earlier,[
        e.when(e.either(r(leaf),in_run),use,[e.put(chosen,i(67))]),
    ])
    accept=[
        select,e.put(previous_id,r(current)),
        e.put(previous_end,b("size_add",r(current),r(run))),
        e.put(previous_blob_end,b("size_add",r(relative),r(width))),
    ]
    scope=[
        current,relative,leaf,bound,
        e.when(e.both(complete_span,valid_coverage),accept,[e.put(good,e.boolean(False))]),
    ]
    one=[
        delta_wire,run_wire,length_wire,offset_wire,*advance_cursors,
        e.when(readable,[delta,run,width,code,
            e.when(e.both(positive_delta,legal_delta,legal_encode,widths),scope,[e.put(good,e.boolean(False))]),
        ],[e.put(good,e.boolean(False))]),
        e.put(row,b("size_add",r(row),z(1))),
    ]
    loop=e.repeat(e.both(r(good),b("size_less_than",r(row),r(count))),*one)

    final=e.when(e.both(r(good),b("size_equal",r(offsets),r(length))),[
        e.put(status,r(chosen)),
        e.when(b("less_than",r(chosen),i(2)),[e.put(final_offset,r(chosen_pos)),e.put(final_width,r(chosen_size))]),
    ])
    scan=[runs,lengths,offsets,row,good,previous_id,previous_end,previous_blob_end,
          chosen,chosen_pos,chosen_size,loop,final]
    body=[length,status,final_offset,final_width,e.when(shape,[first,count,ids,e.when(possible,scan)])]
    result=e.value(result_ty,result_fields,status=r(status),offset=r(final_offset),width=r(final_width))
    function=e.function("read_pmtiles_directory",[data,sought,leaf_bound,tile_bound],
                        {"record":result_ty},body,result)
    return function,result_ty,result_fields


def selected_directory(e, parsed=None):
    """Project the typed selection onto the original fixed-width C output."""
    select, record, fields = directory_selection(e) if parsed is None else parsed
    inputs=[e.parameter("directory","byte_view"), e.parameter("tile_id","size"),
            e.parameter("leaf_bytes","size"), e.parameter("tile_bytes","size")]
    output=e.parameter("selected","byte_output")
    status=e.local("status","i32",e.integer(65))
    state=e.local("selection",{"record":record},e.call(select,*map(e.read,inputs)))
    offset=e.local("offset","size",e.get(e.read(state),fields["offset"]))
    width=e.local("width","size",e.get(e.read(state),fields["width"]))
    publish=e.when(e.binary("less_than",e.read(status),e.integer(2)),
                   [offset,width,*store_words(e,output,[offset,width])])
    check=e.when(e.binary("size_equal",e.length(e.read(output)),e.size(16)),
                 [state,e.put(status,e.get(e.read(state),fields["status"])),publish])
    return e.function("select_pmtiles_directory",[*inputs,output],"i32",[status,check],e.read(status))
