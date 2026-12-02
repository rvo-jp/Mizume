"""Construct a batch fold over zone and stored binary64 total_amount columns."""

from argparse import ArgumentParser
import json
from pathlib import Path
import struct

from benchmarks.native.native_format import library_name
from benchmarks.native.parquet_cents.numeric import Edits, MASK, build_numeric
from benchmarks.native.parquet_zone_count.construction import MAX_BATCH, MAX_ZONE
from benchmarks.support import call

FIELDS = 4
STATE_BYTES = 8 * FIELDS * (MAX_ZONE + 1)


def state_for(zones):
    words = [0] * (FIELDS * (MAX_ZONE + 1))
    for zone, (trips, observed, total) in zones.items():
        begin = FIELDS * zone
        words[begin:begin+FIELDS] = [trips, observed, total & MASK, (total >> 64) & MASK]
    return b"".join(word.to_bytes(8,"little") for word in words)


def batch(e, transform, accumulate, write):
    n, r, i, b, z = e.node, e.read, e.integer, e.binary, e.z
    convert, result_type, known, bits = transform
    add, wide, hi, lo = accumulate

    def length(view):
        return n("view_len", view=r(view))

    def and_(*conditions):
        result = conditions[0]
        for condition in conditions[1:]:
            result = b("and", result, condition)
        return result

    def size_is(left, right):
        return b("size_equal",left,right)

    def word(view, offset):
        return n("view_u32_le",view=r(view),index=offset,on_short=0)

    rows = e.p("rows", "size")
    before, after = e.p("previous", "byte_view"), e.p("next", "byte_output")
    first = tuple(e.p(name, ty) for name,ty in (("zones","byte_view"),("zone_validity","byte_view"),("zone_offset","size")))
    second = tuple(e.p(name, ty) for name,ty in (("totals","byte_view"),("total_validity","byte_view"),("total_offset","size")))

    def shape(column, width):
        values, valid, origin = column
        exact_bits = b("size_add",b("size_add",r(origin),r(rows)),z(7))
        no_mask = and_(size_is(length(valid),z(0)),size_is(r(origin),z(0)))
        with_mask = and_(b("size_less_than",z(0),r(rows)),
                         size_is(length(valid),b("size_shift_right",exact_bits,z(3))))
        return and_(size_is(length(values),b("size_multiply",r(rows),z(width))),
                    b("size_less_than",r(origin),z(8)), b("or",no_mask,with_mask))

    spans_fit = and_(
        b("size_less_than",r(rows),z(MAX_BATCH+1)),
        size_is(length(before),z(STATE_BYTES)),size_is(length(after),z(STATE_BYTES)),
        shape(first,4),shape(second,8),
    )
    status = e.let("status","i32",i(-1))

    def ok():
        return b("equal",r(status),i(0))

    state_type, state_fields = e.record("ZoneTotals",(
        ("trips","size"),("known","size"),("total_lo","size"),("total_hi","size"),
    ))
    rec = {"record":state_type}

    def state(values):
        return e.make(state_type, zip(state_fields,values,strict=True))

    def zero_state():
        return state([z(0) for _ in state_fields])

    local = n("array",name="aggregate",ty=rec,elements=[zero_state()],repeat=MAX_ZONE+1,inline=True)
    stored = e.let("updated","bool",e.truth(False))

    def put(index, value):
        return [n("store_element",array=local,index=index,value=value,status=stored),
                e.branch(r(stored),[],[e.put(status,i(-1))])]

    def load(index):
        return n("load_element",array=local,index=index,otherwise=zero_state())

    slot = e.p("source_index","size")
    position = e.let("source_byte","size",b("size_multiply",r(slot),z(8*FIELDS)))

    def at(offset):
        return b("size_add",r(position),z(offset))

    def read_field(offset):
        low_word = e.extend_word(word(before,at(offset)))
        high_word = e.extend_word(word(before,at(offset+4)))
        return b("size_add",low_word,b("size_multiply",high_word,z(1<<32)))

    initialize = n("for_range",index=slot,start=z(0),end=z(MAX_ZONE+1),
                   body=e.block(position,*put(e.low(r(slot)),state([read_field(i*8) for i in range(FIELDS)]))))

    row = e.let("row","size",z(0))
    zone = e.let("zone","i32",i(0))

    def nonnull(column,label):
        _, valid, origin = column
        bit = e.let(label,"size",b("size_add",r(row),r(origin)))
        cell = n("view_byte",view=r(valid),index=b("size_shift_right",r(bit),z(3)))
        flag = b("bit_and",b("logical_shift_right",cell,b("bit_and",e.low(r(bit)),i(7))),i(1))
        return bit,b("or",size_is(length(valid),z(0)),b("equal",flag,i(1)))

    zone_bit, zone_present = nonnull(first,"zone_bit")
    total_bit, total_present = nonnull(second,"total_bit")
    zone_word = word(first[0],b("size_multiply",r(row),z(4)))

    def invalid_row(zone_error):
        return b("add",b("multiply",b("add",e.low(r(row)),i(1)),i(2)),i(int(zone_error)))

    zone_in_range = and_(b("less_than",i(0),r(zone)),b("less_than",r(zone),i(MAX_ZONE+1)))
    select_zone = e.branch(zone_present,[e.put(zone,zone_word),
                          e.branch(zone_in_range,[],[e.put(status,invalid_row(True))])])
    selected=e.let("current",rec,load(r(zone)))

    def field(index):
        return e.get(r(selected),state_fields[index])

    def increment(index):
        return b("size_add",field(index),z(1))

    amount_offset = e.let("amount_byte","size",b("size_multiply",r(row),z(8)))
    amount = e.let("amount",{"record":result_type},e.apply(convert,
                   word(second[0],b("size_add",r(amount_offset),z(4))),word(second[0],r(amount_offset))))
    updated = e.let("money_total",{"record":wide},e.apply(add,field(3),field(2),e.get(r(amount),bits)))
    new_amount = state([increment(0),increment(1),e.get(r(updated),lo),e.get(r(updated),hi)])
    missing_amount = state([increment(0),field(1),field(2),field(3)])
    overflow = lambda: e.put(status,i(-2))
    record_amount = [amount_offset,amount,e.branch(e.get(r(amount),known),[
        e.branch(size_is(field(1),z(MASK)),[overflow()],[updated,*put(r(zone),new_amount)]),
    ],[e.put(status,invalid_row(False))])]
    run_row = [selected,total_bit,e.branch(size_is(field(0),z(MASK)),[overflow()],
        [e.branch(total_present,record_amount,put(r(zone),missing_amount))])]
    scan = n("while",condition=and_(ok(),b("size_less_than",r(row),r(rows))),
             body=e.block(zone,zone_bit,select_zone,e.branch(ok(),run_row),e.put(row,b("size_add",r(row),z(1)))))

    to_store = e.p("target_index","size")
    record = e.let("record",rec,load(e.low(r(to_store))))

    def write_field(index):
        top = b("size_multiply",r(to_store),z(8*FIELDS))
        offset = b("size_add",top,z(index*8))
        return n("discard",value=e.apply(write,r(after),offset,e.get(r(record),state_fields[index])))

    save = n("for_range",index=to_store,start=z(0),end=z(MAX_ZONE+1),
             body=e.block(record,*(write_field(i) for i in range(FIELDS))))
    body=e.block(status,e.branch(spans_fit,[
        e.put(status,i(0)),local,stored,initialize,row,scan,e.branch(ok(),[save]),
    ]))
    name="parquet_total_cents_batch"
    entry=n("function",name=name,params=[*first,*second,rows,before,after],returns="i32",result=r(status),body=body)
    export=n("c_export",symbol=name,function=entry,signature=dict(
        params=["const_u8_bytes","const_u8_bytes","size","const_u8_bytes","const_u8_bytes","size",
                "size","const_u8_bytes","mutable_u8_bytes"],returns="i32"))
    n("module",name="parquet_totals",functions=[entry],exports=[entry])

    def sample(label,zones,totals,status_code,expected=None,*,capacity=STATE_BYTES):
        initial=[61]*capacity
        a=b"".join(struct.pack("<i",zone) for zone in zones)
        amounts=b"".join(struct.pack("<d",total) for total in totals)
        n("requirement",statement=label,targets=[export],retained=True,expected_result=status_code,
          inputs=[list(a),[],{"size":0},list(amounts),[],{"size":0},{"size":len(zones)},[0]*STATE_BYTES,
                  {"output":{"initial":initial,"expected":initial if expected is None else list(expected)}}])

    sample("Preserve exact signed128 totals of individually valid amounts beyond int64.",
           [1,1,1,2,2,2],[float(1<<56)]*3+[-float(1<<56)]*3,0,
           state_for({1:(3,3,3*100*(1<<56)),2:(3,3,-3*100*(1<<56))}))
    sample("Round half cents to even and retain negative amounts.",
           [1,1,1,2],[0.125,0.375,-0.375,-2.675],0,state_for({1:(3,3,12),2:(1,1,-267)}))
    sample("Reject a late nonfinite amount before touching the new state.",[7,7],[1.0,float("nan")],4)
    sample("Reject a late invalid zone before touching the new state.",[7,266],[1.0,1.0],5)
    sample("Reject a shortened destination.",[],[],-1,capacity=STATE_BYTES-1)


def publish(compiler, work, *, static=False):
    work.mkdir(parents=True,exist_ok=True)
    graph=work/"cents.spg.json"
    edits=Edits()
    batch(edits,*build_numeric(edits))
    edits.commit(compiler,graph)
    (work/"cents_layout.h").write_text(
        "#pragma once\n"
        f"#define MZ_MAX_ZONE {MAX_ZONE}\n#define MZ_MAX_BATCH {MAX_BATCH}\n"
        f"#define MZ_CENT_STATE_BYTES {STATE_BYTES}\n"
    )
    artifact, output = ("static_archive", "parquet-cents.a") if static else ("dylib", library_name("parquet-cents"))
    for action,request in (
        ("build",dict(artifact="c_header",output="cents.h")),
        ("deliver",dict(revision=1,edits=[],artifact=artifact,output=output)),
    ):
        reply,body=call(compiler,graph,action,request)
        if reply["isError"]:
            raise ValueError(body)
    return body


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("compiler",type=Path)
    parser.add_argument("work",type=Path)
    args=parser.parse_args()
    print(json.dumps(publish(args.compiler.resolve(),args.work.resolve()),indent=2))
