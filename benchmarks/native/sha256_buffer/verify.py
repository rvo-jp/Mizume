"""Publish a library and run an ordinary C++ client against independent digests."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
from shutil import copyfile
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.support import ROOT, call

from .construction import component


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()


def accepted(compiler, graph, operation, request):
    response, report = call(compiler,graph,operation,request)
    assert not response["isError"], report
    return report


def publish(compiler, workspace):
    workspace.mkdir(parents=True)
    graph = workspace / "sha.spg.json"
    specification = component(workspace / "buffer.component.json")
    copyfile(ROOT/"stdlib/sha256.spg.json",workspace/"sha256.spg.json")
    artifact = workspace / "libmizume_sha256.a"
    header = workspace / "mizume_sha256.h"
    result = accepted(compiler,graph,"deliver",dict(
        revision=0,artifact="static_archive",output=artifact.name,receipt="summary",
        edits=[dict(op="assemble_component",component=specification.name)]))
    assert result["artifact"]["status"]=="published" and result["artifact"]["sha256"]==digest(artifact)
    assert result["verified_requirements_count"]==13
    approval = accepted(compiler,graph,"overview",dict(include_snapshot_sha256=True))
    accepted(compiler,graph,"build",dict(artifact="c_header",output=header.name,
             revision=approval["revision"],snapshot_sha256=approval["snapshot_sha256"]))
    return graph,header,artifact


def compile_client(path, header, archive, *, link_flags=()):
    source = Path(__file__).with_name("client.cpp")
    run(["clang++","-std=c++17","-O2","-Wall","-Wextra","-Werror","-I",header.parent,
         source,archive,*link_flags,"-o",path],check=True,timeout=45)
    return path


def overlap(client):
    completed = run([client],capture_output=True,check=True,text=True,timeout=15)
    refs = []
    for length in (0,1,55,56,63,64,65,127,128,129,32767,32768,32769):
        expected = sha256(bytes((i*87+53)%256 for i in range(length))).hexdigest()
        refs.extend([expected]*3)
    assert completed.stderr=="" and completed.stdout.splitlines()==refs
    return len(refs)


def file_timings(programs, workloads, repeats):
    reports = {}
    names = list(programs)
    for path in workloads:
        expected = digest(path)
        samples = {kind:[] for kind in names}
        for step in range(repeats+1):
            offset = step % len(names)
            for name in names[offset:]+names[:offset]:
                result = run([programs[name],path],capture_output=True,check=True,text=True,timeout=30)
                measured_digest,time = result.stdout.splitlines()
                assert measured_digest==expected and result.stderr==""
                cpu,wall = time.split()
                if step:
                    samples[name].append([float(cpu),int(wall)])
        reports[path.name] = {
            "bytes":path.stat().st_size,"sha256":expected,
            "implementations":{name:dict(
                cpu_ms=1000*median(value[0] for value in times),
                wall_ms=median(value[1] for value in times)/1_000_000,
                samples_cpu_seconds_and_wall_ns=times) for name,times in samples.items()},
        }
    return reports


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler",type=Path)
    parser.add_argument("workload",type=Path,nargs="+")
    parser.add_argument("--rust",type=Path,help="path to independent Rust archive")
    parser.add_argument("--compare-compiler",type=Path,help="path to a second Mizume compiler")
    parser.add_argument("--repeat",type=int,default=7)
    options=parser.parse_args()
    if options.repeat<1:
        parser.error("repeat must be positive")
    compilers={"mizume":options.compiler.resolve()}
    if options.compare_compiler:
        compilers["alternative"]=options.compare_compiler.resolve()
    with TemporaryDirectory(prefix="mizume-sha-abi-") as folder:
        root=Path(folder).resolve()
        programs, validation, graphs, headers = {}, {}, set(), set()
        for name, compiler in compilers.items():
            graph,header,archive=publish(compiler,root/name)
            programs[name]=compile_client(root/(name+"-client"),header,archive)
            hashes=(digest(graph),digest(header))
            graphs.add(hashes[0])
            headers.add(hashes[1])
            validation[name]={
                "compiler_sha256":digest(compiler),"archive_sha256":digest(archive),
                "cpp_overlap_cases":overlap(programs[name]),"retained_examples":13,
            }
        assert len(graphs)==len(headers)==1
        if options.rust:
            programs["rust"]=compile_client(root/"rust-client",header,options.rust.resolve())
            validation["rust"]={
                "archive_sha256":digest(options.rust.resolve()),"cpp_overlap_cases":overlap(programs["rust"]),
            }
        print(json.dumps(dict(
            spg_sha256=graphs.pop(),header_sha256=headers.pop(),verification=validation,repeat=options.repeat,
            workloads=file_timings(programs,[path.resolve() for path in options.workload],options.repeat),
        ),indent=2))


if __name__=="__main__":
    main()
