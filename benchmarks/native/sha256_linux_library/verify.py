"""Validate warmed and concurrent first calls using the actual Linux compiler."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.native.sha256_buffer.routes import WRAPPER
from benchmarks.native.sha256_buffer.verify import accepted, digest, publish


def observe_emitted_object(compiler, graph, root):
    traces=root/"traces"
    traces.mkdir()
    proxy=root/"clang"
    proxy.write_text(WRAPPER)
    proxy.chmod(0o700)
    clang=shutil.which("clang")
    assert clang
    with patch.dict(os.environ, {
        "MIZUME_EMISSION_OBSERVATIONS":str(traces), "MIZUME_REAL_CLANG":clang,
        "PATH":str(root)+os.pathsep+os.environ["PATH"],
    }):
        accepted(compiler,graph,"build",dict(artifact="object",output="observed.o"))
    (original,) = (path.read_text() for path in traces.iterdir())
    pattern=r"(^define internal [^\n]+ @mizume\.sha256\.hw\.\d+\([^\n]+\nentry:\n)"
    observed,count=re.subn(pattern,r"\1  call void @mizume_probe_native_call()\n",original,flags=re.M)
    assert count==1
    module=root/"instrumented.ll"
    module.write_text(observed+"\ndeclare void @mizume_probe_native_call()\n")
    object_file=root/"instrumented.o"
    run([clang,"-O2","-Wno-override-module","-x","ir","-c",module,"-o",object_file],
        check=True,timeout=30)
    return object_file


def verify(compiler):
    with TemporaryDirectory(prefix="mizume-linux-c-route-") as directory:
        root=Path(directory).resolve()
        graph,header,archive=publish(compiler,root/"library")
        obj=graph.with_name("sha256.o")
        accepted(compiler,graph,"build",dict(artifact="object",output=obj.name))
        instrumented=observe_emitted_object(compiler,graph,root)
        observations={}
        for name,artifact in (("static_archive",archive),("object",obj),("instrumented_object",instrumented)):
            exe=root/f"client-{name}"
            run(["clang++","-std=c++17","-O2","-Wall","-Wextra","-Werror","-pthread","-I",header.parent,
                 Path(__file__).with_name("threads.cpp"),artifact,"-Wl,--wrap=getauxval","-o",exe],
                check=True,timeout=45)
            visits={}
            for mask in (False,True):
                environ=dict(os.environ)
                environ.pop("MIZUME_PROBE_MASK_SHA",None)
                if mask:
                    environ["MIZUME_PROBE_MASK_SHA"]="1"
                result=run([exe],env=environ,check=True,capture_output=True,text=True,timeout=15)
                *replies,counts=result.stdout.splitlines()
                assert replies==[sha256(bytes(range(64))).hexdigest()]*8 and not result.stderr
                calls,native=map(int,counts.split())
                assert native==(72 if name=="instrumented_object" and not mask else 0)
                visits["masked" if mask else "normal"]=dict(queries=calls,native_calls=native)
            observations[name]=visits
        return dict(compiler_sha256=digest(compiler),parallel_first_calls=8,
                    repeat_calls_per_process=64,first_queries=observations)


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("compiler",type=Path)
    print(json.dumps(verify(parser.parse_args().compiler.resolve()),indent=2))
