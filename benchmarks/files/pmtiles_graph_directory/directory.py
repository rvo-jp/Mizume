"""Construct a bounded, packed-column PMTiles directory selector."""

from benchmarks.files.parquet_row_groups.compact import BAD_CURSOR, valid_cursor, varint

CAPACITY = 128 * 1024
MAX_U32 = (1 << 32) - 1
EXCLUSIVE_TILE_LIMIT = ((1 << 64) - 1) // 3


def header(e):
    """Validate the tested PNG/gzip profile and expose six little-endian fields."""
    z, i, r, n, b = e.size, e.integer, e.read, e.node, e.binary
    data, output = e.parameter("header", "byte_view"), e.parameter("sections", "byte_output")
    status = e.local("status", "i32", i(65))
    magic = n("byte_view_literal", bytes=list(b"PMTiles\x03"))
    prefix = n("view_slice", view=r(data), start=z(0), end=z(8))
    shape = e.both(b("size_equal", e.length(r(data)), z(127)),
                   b("size_equal", e.length(r(output)), z(48)),
                   n("view_equal", left=prefix, right=magic),
                   *(b("equal", e.read_byte(r(data),z(at)),i(value))
                     for at,value in ((97,2),(98,1),(99,2))))
    index = e.parameter("section_byte", "size")
    shift = n("if_value", condition=b("size_less_than", r(index),z(16)),
              when_true=z(8), when_false=z(24), returns="size")
    selected = e.read_byte(r(data),b("size_add", r(index),shift))
    write = n("view_write_byte", view=r(output), index=r(index), value=selected)
    copy = n("for_range", index=index, start=z(0), end=z(48),
             body=e.block(n("discard", value=write)))
    statement = e.when(shape,[copy,e.put(status,i(0))])
    return e.function("read_pmtiles_png_header",[data,output],"i32",[status,statement],r(status))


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


def selected_directory(e):
    """Read all entries before exposing the selected range or reporting absence."""
    b, z, i, r, n = e.binary, e.size, e.integer, e.read, e.node
    decode, var_type, fields=varint(e,canonical=False)
    advance=advance_words(e,decode,var_type,fields["cursor"])

    data=e.parameter("directory","byte_view")
    sought=e.parameter("tile_id","size")
    leaf_bound,tile_bound=e.parameter("leaf_bytes","size"),e.parameter("tile_bytes","size")
    output=e.parameter("selected","byte_output")
    length=e.local("extent","size",e.length(r(data)))
    status=e.local("status","i32",i(65))
    shape=e.both(e.size_at_most(r(length),z(CAPACITY)),
                 b("size_less_than",r(sought),z(EXCLUSIVE_TILE_LIMIT)),
                 b("size_equal",e.length(r(output)),z(16)))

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

    def store(word, start):
        index=e.parameter("byte","size")
        shift=b("size_multiply",r(index),z(8))
        byte=e.narrow(b("size_shift_right",r(word),shift))
        value=b("bit_and",byte,i(255))
        position=b("size_add",r(index),z(start))
        write=n("view_write_byte",view=r(output),index=position,value=value)
        return n("for_range",index=index,start=z(0),end=z(8),body=e.block(n("discard",value=write)))

    final=e.when(e.both(r(good),b("size_equal",r(offsets),r(length))),[
        e.put(status,r(chosen)),
        e.when(b("less_than",r(chosen),i(2)),[store(chosen_pos,0),store(chosen_size,8)]),
    ])
    scan=[runs,lengths,offsets,row,good,previous_id,previous_end,previous_blob_end,
          chosen,chosen_pos,chosen_size,loop,final]
    body=[length,status,e.when(shape,[first,count,ids,e.when(possible,scan)])]
    return e.function("select_pmtiles_directory",[data,sought,leaf_bound,tile_bound,output],
                      "i32",body,r(status))
