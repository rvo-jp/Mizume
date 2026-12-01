"""Build one bounded SPG comparison over the two collected tar manifests."""

from benchmarks.files.verified_release_cli.collect import DIGEST_BYTES, SLOT_BYTES

ROWS_PER_SIDE = 8192
# Each changed path is at most 256 ASCII bytes. A unified row needs at
# most 16 more bytes, and the two provenance rows together use under 1 KiB.
REPORT_LIMIT = 5 << 20
BAD_LIST = 1
DUPLICATE = 2
LARGE_REPORT = 3


def compare_function(e):
    n, r, i, b = e.node, e.read, e.integer, e.binary

    def s(value):
        return n("size", value=value)

    def param(name, ty):
        return n("parameter", name=name, ty=ty)

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def put(binding, value):
        return n("set", binding=binding, value=value)

    def block(*statements):
        return n("block", statements=list(statements))

    def branch(condition, yes, no=()):
        return n("if", condition=condition, then_block=block(*yes), else_block=block(*no))

    def choose(ty, condition, yes, no):
        return n("if_value", returns=ty, condition=condition, when_true=yes, when_false=no)

    def invert(value):
        return choose("bool", value, n("bool", value=False), n("bool", value=True))

    def length(view):
        return n("view_len", view=view)

    def byte(view, offset):
        return n("view_byte", view=view, index=offset)

    def part(view, lo, hi):
        return n("view_slice", view=view, start=lo, end=hi)

    def find(view, start, value):
        return n("view_find", view=view, start=start, ranges=[[value,value]])

    def literal(text):
        return n("byte_view_literal", bytes=list(text.encode("ascii")))

    def equal(left, right):
        return b("equal", left, right)

    def same_view(left, right):
        return n("view_equal", left=left, right=right)

    def plus(left, right):
        return b("size_add", left, right)

    def narrow(value):
        return n("size_low_i32", value=value)

    def widen(value):
        return n("size_from_u32", value=value)

    def minimum(left, right):
        return choose("i32", b("less_than",left(),right()), left(), right())

    def array(name, count):
        return n("array", name=name, ty="i32", elements=[i(0)], repeat=count)

    def load(array_id, index):
        return n("load_element", array=array_id, index=index)

    def store(array_id, index, value):
        return n("store_element", array=array_id, index=index, value=value)

    body_data = param("collected_lists", "byte_view")
    old_size, new_size = (param(name,"size") for name in ("old_size", "new_size"))
    old_name, new_name, old_pin, new_pin = (param(name,"byte_view") for name in ("old_name","new_name","old_pin","new_pin"))
    output = param("destination_view", "byte_output")
    status = let("comparison_status", "i32", i(0))
    written = let("report_bytes", "size", s(0))
    count = let("total_rows", "i32", i(0))
    report = n("byte_buffer", name="difference_report")
    rows = 2 * ROWS_PER_SIDE
    key_start,key_end,mode_start,mode_end,digest_start,kind,side = range(7)
    row_fields = array("archive_row_fields", rows * 7)
    order = array("ordered_rows", rows)
    scratch = array("next_order", rows)

    def field_index(row, key):
        return b("add", b("multiply", row, i(7)), i(key))

    def field(row, key):
        return load(row_fields, field_index(row, key))

    def item(row, lo, hi):
        return part(r(body_data), widen(field(row(),lo)), widen(field(row(),hi)))

    def key_order(left, right):
        return n("view_compare", left=item(left,key_start,key_end), right=item(right,key_start,key_end))

    side_index = param("archive_side", "size")
    def first_side():
        return b("size_equal", r(side_index), s(0))
    base = let("slot_offset", "size", choose("size",first_side(),s(0),s(SLOT_BYTES)))
    begin = let("list_begin", "size", plus(r(base),s(DIGEST_BYTES)))
    occupied = let("occupied", "size", choose("size",first_side(),r(old_size),r(new_size)))
    table = let("list", "byte_view", part(r(body_data),r(begin),plus(r(begin),r(occupied))))
    asset_length = let("asset_length", "size", choose("size",first_side(),length(r(old_name)),length(r(new_name))))
    stem_length = let("basename_bytes", "size", b("size_subtract",r(asset_length),s(7)))

    def side_matches(make_view, lo, hi):
        def matches(name):
            return same_view(make_view(),part(r(name),lo(),hi()))
        return choose("bool",first_side(),matches(old_name),matches(new_name))

    prefix_ok = b("and",b("size_less_than",s(7),r(asset_length)),
                  side_matches(lambda:literal(".tar.gz"),lambda:r(stem_length),lambda:r(asset_length)))
    cursor = let("next_list_row", "size", s(0))
    report_count = let("rows_in_archive", "i32", i(0))
    commit = same_view(part(r(table),s(0),s(7)),literal("commit\t"))
    skip_commit = branch(commit,[put(cursor,plus(find(r(table),s(7),10),s(1)))])
    newline = let("next_lf", "size", find(r(table),r(cursor),10))
    # Tab boundaries are computed once on the already-generated list.
    one = let("kind_end", "size", find(r(table),r(cursor),9))
    two = let("mode_end", "size", find(r(table),plus(r(one),s(1)),9))
    three = let("size_end", "size", find(r(table),plus(r(two),s(1)),9))
    four = let("path_end", "size", find(r(table),plus(r(three),s(1)),9))
    raw_start = let("raw_path_start","size",plus(r(three),s(1)))
    path = let("archive_path", "byte_view", part(r(table),r(raw_start),r(four)))
    role = let("member_kind", "i32", byte(r(table),r(cursor)))
    root = let("root_directory", "bool", b("and",equal(r(role),i(ord("5"))),side_matches(lambda:r(path),lambda:s(0),lambda:r(stem_length))))
    root_prefix = side_matches(lambda:part(r(path),s(0),r(stem_length)),lambda:s(0),lambda:r(stem_length))
    child = b("and",b("size_less_than",plus(r(stem_length),s(1)),length(r(path))),
              b("and",root_prefix,equal(byte(r(path),r(stem_length)),i(ord("/")))))
    allowed_path = b("or",r(root),child)
    rel_start = let("relative_name_start", "size", choose("size",r(root),r(four),
                         plus(plus(r(raw_start),r(stem_length)),s(1))))
    regular = equal(r(role),i(ord("0")))
    correct_digest = choose("bool",regular,
                            b("size_equal",r(newline),plus(r(four),s(65))),
                            b("size_equal",r(newline),plus(r(four),s(2))))
    facts = [
        narrow(plus(r(begin),r(rel_start))),narrow(plus(r(begin),r(four))),
        narrow(plus(r(begin),plus(r(one),s(1)))),narrow(plus(r(begin),r(two))),
        narrow(plus(r(begin),plus(r(four),s(1)))),r(role),narrow(r(side_index)),
    ]
    collect = [rel_start, *(store(row_fields,field_index(r(count),key),value) for key,value in enumerate(facts)),
               store(order,r(count),r(count)),put(count,b("add",r(count),i(1))),
               put(report_count,b("add",r(report_count),i(1)))]
    safe_width = b("and",b("size_less_than",r(four),r(newline)),
                   b("size_equal",r(one),plus(r(cursor),s(1))))
    can_index = b("and",b("less_than",r(report_count),i(ROWS_PER_SIDE)),
                  b("size_less_than",r(newline),length(r(table))))
    format_ok = branch(
        b("and",allowed_path,correct_digest),collect,[put(status,i(BAD_LIST))])
    parse = branch(b("and",safe_width,can_index),[raw_start,path,role,root,format_ok],
                   [put(status,i(BAD_LIST))])
    remaining = b("and",equal(r(status),i(0)),b("size_less_than",r(cursor),length(r(table))))
    gather = n("while",condition=remaining,body=block(newline,one,two,three,four,parse,
                                                    put(cursor,plus(r(newline),s(1)))))
    validate = branch(prefix_ok,[skip_commit,gather],[put(status,i(BAD_LIST))])
    index = n("for_range",index=side_index,start=s(0),end=s(2),
              body=block(branch(equal(r(status),i(0)),[base,begin,occupied,table,asset_length,stem_length,cursor,report_count,validate])))

    # Merge sorted runs. Row descriptors stay in their original arrays.
    run_width = let("sorted_run_length", "i32", i(1))
    run_start = let("run_start", "i32", i(0))
    middle = let("split", "i32", minimum(lambda:b("add",r(run_start),r(run_width)),lambda:r(count)))
    end = let("merge_end", "i32", minimum(lambda:b("add",r(middle),r(run_width)),lambda:r(count)))
    left = let("left_item", "i32", r(run_start))
    right = let("right_item", "i32", r(middle))
    destination = let("write_item", "i32", r(run_start))
    left_exists = b("less_than",r(left),r(middle))
    right_exists = b("less_than",r(right),r(end))
    compare_keys = key_order(lambda:load(order,r(left)),lambda:load(order,r(right)))
    prefer_left = choose("bool",right_exists,b("less_than",compare_keys,i(1)),n("bool",value=True))
    taking_left = choose("bool",left_exists,prefer_left,n("bool",value=False))
    def take(cursor):
        return [store(scratch,r(destination),load(order,r(cursor))),put(cursor,b("add",r(cursor),i(1)))]
    merge = n("while",condition=b("less_than",r(destination),r(end)),body=block(
        branch(taking_left,take(left),take(right)),put(destination,b("add",r(destination),i(1)))))
    merge_pass = n("while",condition=b("less_than",r(run_start),r(count)),body=block(
        middle,end,left,right,destination,merge,put(run_start,r(end))))
    write = param("restore_sorted_index", "size")
    write_index = narrow(r(write))
    handover = n("for_range",index=write,start=s(0),end=widen(r(count)),
                 body=block(store(order,write_index,load(scratch,narrow(r(write))))))
    sort = n("while",condition=b("less_than",r(run_width),r(count)),body=block(
        run_start,merge_pass,handover,put(run_width,b("multiply",r(run_width),i(2)))))

    def text(value):
        return n("append_text", buffer=report, text=value)

    def append(view):
        current = let("report_tail", "size", length(n("buffer_view", buffer=report)))
        reserve = n("append_repeated_byte", buffer=report, value=i(0), count=narrow(length(view())))
        copied = n("view_copy", source=view(), output=n("buffer_view", buffer=report, writable=True), offset=r(current))
        return [current,reserve,branch(invert(copied),[put(status,i(LARGE_REPORT))])]

    lowercase = list(range(128))
    lowercase[ord("A"):ord("F")+1] = range(ord("a"),ord("f")+1)

    def append_digest(view):
        p = param("digest_byte", "size")
        value = n("i32_table", index=byte(view,r(p)), values=lowercase, default=-1)
        return n("for_range", index=p, start=s(0), end=s(DIGEST_BYTES),
                 body=block(n("append_byte", buffer=report, value=value)))

    provenance = [text("release-diff\t1\n")]
    for side_label, name, pin, offset in (("old",old_name,old_pin,0),("new",new_name,new_pin,SLOT_BYTES)):
        checksum = part(r(body_data),s(offset),s(offset + DIGEST_BYTES))
        provenance += [text(side_label+"\t"),*append(lambda:r(name)),text("\t"),append_digest(r(pin)),
                       text("\t"),append_digest(checksum),text("\n")]

    next_group = let("first_sorted_row", "i32", i(0))
    first_row = let("current_path", "i32", load(order,r(next_group)))
    scan_row = let("next_group_row", "i32", r(next_group))
    from_old = let("old_row", "i32", i(-1))
    from_new = let("new_row", "i32", i(-1))
    actual = let("current_group_row", "i32", load(order,r(scan_row)))
    same_key = equal(key_order(lambda:r(first_row),lambda:load(order,r(scan_row))),i(0))
    has_row = choose("bool",b("less_than",r(scan_row),r(count)),same_key,n("bool",value=False))

    def remember(binding):
        return branch(equal(r(binding),i(-1)),[put(binding,r(actual))],[put(status,i(DUPLICATE))])

    select_row = branch(equal(field(r(actual),side),i(0)),[remember(from_old)],[remember(from_new)])
    scan_group = n("while",condition=b("and",equal(r(status),i(0)),has_row),body=block(
        actual,select_row,put(scan_row,b("add",r(scan_row),i(1)))))

    def present_regular(binding):
        return choose("bool",equal(r(binding),i(-1)),n("bool",value=False),
                      equal(field(r(binding),kind),i(ord("0"))))

    old_regular = let("old_is_regular", "bool", present_regular(from_old))
    new_regular = let("new_is_regular", "bool", present_regular(from_new))

    def fragment(binding):
        start = widen(field(r(binding),digest_start))
        return part(r(body_data),start,plus(widen(field(r(binding),digest_start)),s(DIGEST_BYTES)))

    mode_changed = let("mode_changed", "bool", invert(same_view(
        item(lambda:r(from_old),mode_start,mode_end),item(lambda:r(from_new),mode_start,mode_end))))
    content_changed = let("content_changed", "bool", invert(same_view(fragment(from_old),fragment(from_new))))

    def path_line():
        return [*append(lambda:item(lambda:r(first_row),key_start,key_end)),text("\n")]

    both_fields = branch(r(content_changed),
                         [branch(r(mode_changed),[text("M\tcontent+mode\t")],[text("M\tcontent\t")])],
                         [text("M\tmode\t")])
    changed = branch(b("or",r(mode_changed),r(content_changed)),[both_fields,*path_line()])
    decide = branch(r(old_regular),
                    [branch(r(new_regular),[mode_changed,content_changed,changed],[text("D\t"),*path_line()])],
                    [branch(r(new_regular),[text("A\t"),*path_line()])])
    after_scan = branch(equal(r(status),i(0)),[old_regular,new_regular,decide,put(next_group,r(scan_row))])
    differences = n("while",condition=b("and",equal(r(status),i(0)),b("less_than",r(next_group),r(count))),
                    body=block(first_row,scan_row,from_old,from_new,scan_group,after_scan))
    enough_room = invert(b("size_less_than",s(REPORT_LIMIT),length(n("buffer_view",buffer=report))))
    copied = n("view_copy",source=n("buffer_view",buffer=report),output=r(output),offset=s(0))
    ready = branch(b("and",equal(r(status),i(0)),enough_room),
                   [branch(copied,[put(written,length(n("buffer_view",buffer=report)))],[put(status,i(LARGE_REPORT))])],
                   [branch(equal(r(status),i(0)),[put(status,i(LARGE_REPORT))])])
    rendered = branch(equal(r(status),i(0)),[run_width,sort,*provenance,next_group,differences,ready])
    result_fields = [n("record_field",name="status",ty="i32"),n("record_field",name="bytes",ty="size")]
    result_record = n("record_type",name="ArchiveDifference",fields=result_fields)
    result = n("record_value",record=result_record,fields=[dict(field=field,value=r(value))
                         for field,value in zip(result_fields,(status,written),strict=True)])
    fn = n("function",name="compare_archive_manifests",
           params=[body_data,old_size,new_size,old_name,new_name,old_pin,new_pin,output],
           returns={"record":result_record},body=block(status,written,count,report,row_fields,order,scratch,index,rendered),result=result)
    return fn, result_record, *result_fields
