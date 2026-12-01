"""Replace PMTiles directory inspection and header parsing with structural operations."""

from argparse import ArgumentParser
from hashlib import file_digest
import gzip
import json
import os
from pathlib import Path
import runpy
from shutil import copyfile
import struct
from subprocess import run
import sys

from benchmarks.files.parquet_row_groups.compact import Edits
from benchmarks.files.pmtiles_graph_directory.directory import CAPACITY, header, selected_directory
from benchmarks.support import ROOT, call

BASE = "9c714dee20e07400a8e425836beaf236b8d88ee2"
SOURCE = "benchmarks/files/pmtiles_directory"


def baseline(path):
    return run(["git","show",f"{BASE}:{path}"],cwd=ROOT,check=True,capture_output=True,timeout=10).stdout


def archive(work, zlib):
    """Keep the previous bounded inflate adapter as the only external call."""
    source = work/"inflate_directory.c"
    source.write_bytes(baseline(f"{SOURCE}/inflate_directory.c"))
    run(["clang","-std=c17","-O2","-Wall","-Wextra","-Werror","-Wpedantic","-fPIC",
         "-I",zlib,"-c",source.name,"-o","inflate.o"], cwd=work,check=True,timeout=20)
    copyfile(zlib/"libz.a",work/"zlib.a")
    output=work/"foreign.a"
    if sys.platform=="darwin":
        run(["libtool","-static","-D","-o",output.name,"inflate.o","zlib.a"],cwd=work,check=True,timeout=20)
    else:
        run(["ar","-M"],cwd=work,input=b"create foreign.a\naddlib zlib.a\naddmod inflate.o\nsave\nend\n",
            check=True,timeout=20)
    with output.open("rb") as file:
        digest = file_digest(file,"sha256").hexdigest()
    (work/"archives").mkdir()
    output.replace(work/"archives"/f"{digest}.a")
    return digest


def fixture(directory, tile=b"abcdefgh", *, leaf=b""):
    root=gzip.compress(directory,mtime=0)
    prefix=bytearray(127)
    prefix[:8]=b"PMTiles\x03"
    prefix[97:100]=bytes([2,1,2])
    leaf_start=127+len(root)
    struct.pack_into("<8Q",prefix,8,127,len(root),0,0,leaf_start,len(leaf),leaf_start+len(leaf),len(tile))
    return bytes(prefix)+root+leaf+tile


def cases():
    # Two entries starting at IDs 4 and 8, with two bytes per tile.
    yield "Refuse the entire directory if an unselected blob leaves its section.", fixture(
        bytes([2,4,4,1,1,2,2,1,8])), "4", "old", 65
    yield "Refuse a malformed last offset even after finding the first tile.", fixture(
        bytes([2,4,4,1,1,2,2,1,128])), "4", "old", 65
    yield "Refuse logically overlapping tile runs.", fixture(
        bytes([2,4,4,5,1,2,2,1,3])), "4", "old", 65
    yield "Retain compatibility with bounded non-shortest varints.", fixture(
        bytes([0x81,0,4,1,2,1])), "4", "ab", 0
    # Explicit offsets 5 and 1 are backward; zero then steps from 1 past length 2.
    yield "Follow a valid implicit offset after a backward explicit offset.", fixture(
        bytes([3,4,4,4,1,1,1,2,2,2,6,2,0])), "12", "de", 0


def compose(base, digest):
    nodes = base["nodes"]

    def unique(predicate):
        match, = [(key,node) for key,node in nodes.items() if predicate(node)]
        return match

    def declaration(kind,name):
        return unique(lambda node:node["kind"]==kind and node.get("name")==name)[0]

    def imported(symbol):
        return unique(lambda node:node["kind"]=="c_import" and node["symbol"]==symbol)[0]

    def foreign_call(identifier):
        return unique(lambda node:node["kind"]=="unsafe_c_call" and node["import"]==identifier)

    e = Edits(next_id=max(nodes)+1)
    check_header = header(e)
    lookup = selected_directory(e)

    old_header = imported("mizume_png_pmtiles_header")
    old_search = imported("mizume_find_pmtiles_window")
    header_call, header_expr = foreign_call(old_header)
    replace_call, old = foreign_call(old_search)
    e.replace(header_call,kind="call",function=check_header,args=header_expr["args"])
    compressed, tile_id, window = old["args"]

    result, members = e.record("PmtilesInflateResult", status="i32", bytes_written="size")
    decode = e.node("c_import", symbol="mizume_inflate_directory", archive=digest,
                    signature=dict(params=["const_u8_bytes","mutable_u8_bytes"],returns="i32"),
                    result=dict(record=result,returned=members["status"],
                                lengths=[dict(parameter=1,field=members["bytes_written"])]))
    storage = e.node("byte_buffer",name="expanded_directory")
    allocate = e.node("append_repeated_byte",buffer=storage,value=e.integer(0),count=e.integer(CAPACITY))
    mutable = e.node("buffer_view",buffer=storage,writable=True)
    inflate = e.node("unsafe_c_call",**{"import":decode},args=[compressed,mutable])
    decoded = e.local("decoded",{"record":result},inflate)
    code = e.local("inflate_status","i32",e.get(e.read(decoded),members["status"]))
    extent = e.local("decoded_length","size",e.get(e.read(decoded),members["bytes_written"]))
    expanded = e.node("view_slice",view=e.node("buffer_view",buffer=storage),
                      start=e.size(0),end=e.read(extent))
    status = lambda: e.binary("equal",e.read(code),e.integer(0))
    bounds = e.both(status(),e.size_at_most(e.read(extent),e.size(CAPACITY)))
    invalid = e.node("if_value", condition=status(),when_true=e.integer(65),
                     when_false=e.read(code),returns="i32")
    args = [expanded,tile_id,
            e.read(declaration("let","leaf_width")),e.read(declaration("let","tile_width")),window]
    e.replace(replace_call,kind="if_value",condition=bounds,when_true=e.call(lookup,*args),
              when_false=invalid,returns="i32")
    selection = declaration("let","selection")
    loop_block,loop = unique(lambda node:node["kind"]=="block" and selection in node["statements"])
    before,after = list(loop["statements"]),[storage,allocate,decoded,code,extent]
    index=before.index(selection)
    e.replace(loop_block,kind="block",statements=[*before[:index],*after,*before[index:]])

    entry=base["entry"]
    for label,data,tile,expected,exit_code in cases():
        payload=list(data)
        e.node("requirement",targets=[entry],retained=True,statement=label,exit_code=exit_code,
               argv=["input","output",tile],streams=dict(stdout="",stderr=""),
               files=dict(setup=dict(input=payload,output="old"),
                          expect=dict(input=payload,output=expected)))

    for old in (old_header,old_search):
        del nodes[old]
    next_id=max(nodes)+1
    # IDs were reserved before dropping the two imports, which are inside the
    # baseline. New nodes are inserted in order, including the reserved function.
    assert e.requests[0]==dict(op="begin",revision=0)
    for request in e.requests[1:]:
        if request["op"]=="replace":
            assert request["id"] in nodes
            nodes[request["id"]]=request["node"]
        else:
            assert request["op"]=="insert"
            nodes[next_id]=request["node"]
            next_id+=1
    assert next_id==e.next_id
    return base


def build(compiler, zlib, work):
    work.mkdir(parents=True)
    digest=archive(work,zlib)
    generator=work/"tile_template.py"
    generator.write_bytes(baseline(f"{SOURCE}/tile_component.py"))
    dependency=json.loads(baseline("apps/line-slice/slice.component.json"))
    numeric=next(item for item in dependency["dependencies"] if item["module"]=="decimal")
    (work/"numeric.spg.json").write_bytes(baseline("stdlib/numeric.spg.json"))
    original=runpy.run_path(str(generator))["component"](digest,numeric)
    candidate=compose(original,digest)
    component=work/"tile.component.json"
    component.write_text(json.dumps(candidate,separators=(",",":"))+"\n")
    graph=work/"tile.spg.json"
    native_archives="MIZUME_NATIVE_ARCHIVES"
    old=os.environ.get(native_archives)
    os.environ[native_archives]=str(work/"archives")
    try:
        reply,assembly=call(compiler,graph,"apply",dict(
            revision=0,edits=[dict(op="assemble_component",component=component.name)]))
        if reply["isError"]:
            raise ValueError(assembly)
        reply,abi=call(compiler,graph,"build",dict(artifact="c_import_header",output="foreign.h"))
        if reply["isError"]:
            raise ValueError(abi)
        run(["clang","-std=c17","-Wall","-Wextra","-Werror","-Wpedantic","-I",zlib,
             "-include","foreign.h","-fsyntax-only","inflate_directory.c"],cwd=work,check=True,timeout=20)
        reply,receipt=call(compiler,graph,"deliver",dict(
            revision=assembly["revision"],edits=[],output="select-pmtiles"))
        if reply["isError"]:
            raise ValueError(receipt)
    finally:
        if old is None:
            del os.environ[native_archives]
        else:
            os.environ[native_archives]=old
    nodes=json.loads(graph.read_text())["nodes"]
    external=[node["symbol"] for node in nodes.values() if node["kind"]=="c_import"]
    assert external==["mizume_inflate_directory"], external
    publication={key:receipt[key] for key in ("artifact","revision","verified_requirements")}
    return dict(foreign_archive_sha256=digest,publication=publication,c_imports=external)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    for name in ("compiler","zlib","work"):
        p.add_argument(name,type=Path)
    args=p.parse_args()
    print(json.dumps(build(args.compiler.resolve(),args.zlib.resolve(),args.work.resolve()),indent=2))
