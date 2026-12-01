"""Construct a caller-owned SHA-256 buffer API with ordinary graph nodes."""

from hashlib import sha256
import json
from pathlib import Path

from benchmarks.support import GraphEdits, ROOT


MAX_INPUT = 1 << 30
DIGEST_BYTES = 32
STATUS_INVALID = 65


def component(destination):
    controls = GraphEdits()
    node, read, i32, binary = controls.node, controls.read, controls.integer, controls.binary
    digest_type, start, absorb, finish, ready, word = range(4000,4006)
    state_type = {"record":digest_type}

    def parameter(name, ty):
        return node("parameter", name=name, ty=ty)

    def sized(value):
        return node("size", value=value)

    def call(function, *args):
        return node("call", function=function, args=list(args))

    def block(*statements):
        return node("block", statements=list(statements))

    def let(name, ty, value):
        return node("let", name=name, ty=ty, value=value)

    def condition(value, *statements):
        return node("if", condition=value, then_block=block(*statements), else_block=block())

    def for_range(index, end, *statements):
        return node("for_range", index=index, start=sized(0), end=end, body=block(*statements))

    def view_len(binding):
        return node("view_len", view=read(binding))

    def borrow(binding, start_offset, end):
        return node("view_slice", view=read(binding), start=start_offset, end=end)

    source = parameter("source", "byte_view")
    state = let("chaining_state",state_type,call(start))
    length = let("length","size",view_len(source))
    blocks = let("whole_blocks","size",binary("size_shift_right",read(length),sized(6)))
    offset = parameter("block_number","size")
    begin = let("block_begin","size",binary("size_multiply",read(offset),sized(64)))
    end = binary("size_add",read(begin),sized(64))
    next_value = node("set",binding=state,value=call(absorb,read(state),borrow(source,read(begin),end)))
    whole = for_range(offset,read(blocks),begin,next_value)
    first_tail = let("tail_offset","size",binary("size_multiply",read(blocks),sized(64)))
    tail = borrow(source,read(first_tail),read(length))
    consume_tail = condition(binary("size_less_than",read(first_tail),read(length)),
                             node("set",binding=state,value=call(absorb,read(state),tail)))
    finished = call(finish,read(state))
    digest = node("function",name="digest_span",params=[source],returns=state_type,
                  body=block(state,length,blocks,whole,first_tail,consume_tail),result=finished)

    message = parameter("input","byte_view")
    output = parameter("output","byte_output")
    status = let("status","i32",i32(STATUS_INVALID))
    value = let("final_digest",state_type,call(digest,read(message)))
    wi = parameter("word_index","size")
    bi = parameter("byte_index","size")
    word_value = let("word","i32",call(word,read(value),node("size_low_i32",value=read(wi))))
    shift = binary("multiply",binary("subtract",i32(3),node("size_low_i32",value=read(bi))),i32(8))
    digit = binary("bit_and",binary("logical_shift_right",read(word_value),shift),i32(255))
    index = binary("size_add",binary("size_multiply",read(wi),sized(4)),read(bi))
    write = node("view_write_byte",view=read(output),index=index,value=digit)
    bytes_loop = for_range(bi,sized(4),node("discard",value=write))
    digest_loop = for_range(wi,sized(8),word_value,bytes_loop)
    commit = condition(call(ready,read(value)),digest_loop,node("set",binding=status,value=i32(0)))
    limited = binary("size_less_than",view_len(message),sized(MAX_INPUT+1))
    has_capacity = binary("size_less_than",sized(DIGEST_BYTES-1),view_len(output))
    permitted = condition(binary("and",limited,has_capacity),value,commit)
    entry = node("function",name="sha256_buffer",params=[message,output],returns="i32",
                 body=block(status,permitted),result=read(status))
    node("module",name="sha256_buffers",functions=[digest,entry],exports=[entry])
    native = node("c_export",symbol="mizume_sha256_buffer",function=entry,
                  signature=dict(params=["const_u8_bytes","mutable_u8_bytes"],returns="i32"))

    for size in (0,3,55,56,63,64,65,128,129,32769):
        data = b"abc" if size==3 else bytes((i*87+53)%256 for i in range(size))
        initial = bytes([0xD5])*33
        written = sha256(data).digest()+initial[DIGEST_BYTES:]
        node("requirement",statement=f"Digest {size} bytes with one untouched tail byte.",
             targets=[native],retained=True,expected_result=0,
             inputs=[list(data),dict(output=dict(initial=list(initial),expected=list(written)))])
    for capacity in (0,31,32):
        data = b"abc"
        initial = bytes([0x30])*capacity
        success = capacity==DIGEST_BYTES
        node("requirement",statement=f"Observe the output boundary at {capacity} bytes.",
             targets=[native],retained=True,expected_result=0 if success else STATUS_INVALID,
             inputs=[list(data),dict(output=dict(initial=list(initial),
                     expected=list(sha256(data).digest() if success else initial)))])

    base = json.loads((ROOT/"apps/sha256-file/digest.component.json").read_bytes())
    sha = base["dependencies"][0]
    assert sha["module"]=="sha256"
    destination.write_text(json.dumps(dict(format=1,entry=None,dependencies=[sha],
                          nodes={str(i): item["node"] for i,item in enumerate(controls.requests[1:],1)}),
                          separators=(",",":"))+"\n")
    return destination
