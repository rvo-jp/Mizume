"""Apply one cumulative policy to 200 existing calls of a native reader."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.literal_repair_replay import call

READS = 200
LIMIT = 400
CASES = (
    ("empty", b"", 0, 0),
    ("one_byte", b"a", 1, 1),
    ("exact_total", b"ab", 2, 2),
    ("each_allowed_total_exceeded", b"abc", 3, 65),
    ("one_read_exceeded", b"abcd", 65, 65),
    ("missing", None, 74, 74),
)

RUST = r'''
use std::{cell::Cell, ffi::OsStr, fs::File, io::Read};

#[derive(Clone, Copy)]
struct Path<'a> { name: &'a OsStr, remaining: &'a Cell<u64> }

fn length(path: Path<'_>) -> Result<i32, i32> {
    let input = File::open(path.name).map_err(|_| 74)?;
    let limit = 3.min(path.remaining.get());
    let mut data = Vec::with_capacity(4);
    input.take(limit + 1).read_to_end(&mut data).map_err(|_| 74)?;
    if data.len() as u64 > limit { return Err(65); }
    if cfg!(cumulative) { path.remaining.set(path.remaining.get() - data.len() as u64); }
    Ok(data.len() as i32)
}
fn main() {
    let args: Vec<_> = std::env::args_os().collect();
    let budget = Cell::new(if cfg!(cumulative) { 400 } else { u64::MAX });
    let path = Path { name: &args[1], remaining: &budget };
    let mut last = 0;
    for _ in 0..200 {
        last = length(path).unwrap_or_else(|code| std::process::exit(code));
    }
    std::process::exit(last);
}
'''

CPP = r'''
#include <algorithm>
#include <cstdlib>
#include <fstream>

struct Path { const char *name; unsigned long long *remaining; };
int length(Path path) {
    std::ifstream file(path.name, std::ios::binary);
    if (!file) std::exit(74);
    auto limit = std::min(3ULL, *path.remaining);
    char bytes[4];
    file.read(bytes, static_cast<std::streamsize>(limit + 1));
    if (file.bad() || (file.fail() && !file.eof())) std::exit(74);
    auto read = static_cast<unsigned long long>(file.gcount());
    if (read > limit) std::exit(65);
#if CUMULATIVE
    *path.remaining -= read;
#endif
    return static_cast<int>(read);
}
int main(int, char **argv) {
    unsigned long long budget = CUMULATIVE ? 400 : ~0ULL;
    Path path{argv[1], &budget};
    int last = 0;
    for (int i = 0; i < 200; ++i) last = length(path);
    return last;
}
'''


def policy(entry, parameter, amount, **options):
    return dict(kind="requirement",statement="Limit input consumption",targets=[entry],retained=True,
                file_read_limits=[dict(parameter=parameter,max_bytes=amount,**options)])


def grade(binary, directory, cumulative):
    probe = directory/"input.bin"
    evidence = []
    for label, data, per_read, per_invocation in CASES:
        probe.unlink(missing_ok=True)
        if data is not None:
            probe.write_bytes(data)
        expected = per_invocation if cumulative else per_read
        run = subprocess.run([binary,probe],cwd=directory,capture_output=True,timeout=5)
        if run.returncode!=expected or run.stdout or (data is not None and probe.read_bytes()!=data):
            raise ValueError((binary,label,expected,run.returncode))
        evidence.append(dict(case=label,expected=expected,actual=run.returncode))
    return evidence


def native(binary, work):
    e = GraphEdits()
    argument = e.node("parameter",name="file",ty="path")
    data = e.node("byte_buffer",name="data",source=e.read(argument))
    reader = e.node("function",name="read_stage",params=[argument],returns="i32",
                    body=e.node("block",statements=[data]),result=e.node("byte_len",buffer=data))
    entry_arg = e.node("parameter",name="input",ty="path")
    stages = [e.node("let",name=f"part{at}",ty="i32",
                     value=e.node("call",function=reader,args=[e.read(entry_arg)]))
              for at in range(READS)]
    entry = e.node("function",name="main",params=[entry_arg],returns="i32",
                   body=e.node("block",statements=stages),result=e.read(stages[-1]))
    e.requests.append(dict(op="set_entry",entry=entry))
    e.node(**policy(entry,entry_arg,3))
    stable = e.node("requirement",statement="Read two bytes in every stage",targets=[entry],retained=True,
                    inputs=["data"],exit_code=2,files={"setup":{"data":"ab"},"expect":{"data":"ab"}})
    project = work/"program.spg.json"
    e.commit(binary,project)
    before = json.loads(project.read_bytes())
    rows = []
    for label, cumulative in (("per_read",False),("per_invocation",True)):
        if cumulative:
            reply,receipt = call(binary,project,"apply",dict(revision=before["revision"],verify=True,edits=[
                dict(op="insert",node=policy(entry,entry_arg,LIMIT,scope="per_invocation")),
            ]))
            if reply["isError"] or receipt["verified_requirements"] != [stable]:
                raise ValueError(receipt)
            after = json.loads(project.read_bytes())
            if any(after["nodes"][id]!=node for id,node in before["nodes"].items()):
                raise ValueError("the resource policy must not perform any source changes")
        reply,receipt = call(binary,project,"build",dict(output=label))
        if reply["isError"]:
            raise ValueError(receipt)
        rows.append(dict(scope=label,cases=grade(work/label,work,cumulative)))
    return rows


def controls(work):
    results = {}
    for arm, source, suffix in (("rust",RUST,"rs"),("cpp",CPP,"cpp")):
        file = work/f"control.{suffix}"
        file.write_text(source)
        rows = []
        for cumulative in (False,True):
            binary = work/f"{arm}-{cumulative}"
            flags = (["rustc","-O",*(["--cfg","cumulative"] if cumulative else [])] if arm=="rust"
                     else ["clang++","-std=c++17","-O3",f"-DCUMULATIVE={int(cumulative)}"])
            subprocess.run([*flags,file,"-o",binary],check=True,timeout=25)
            rows.append(dict(scope="per_invocation" if cumulative else "per_read",
                             cases=grade(binary,work,cumulative)))
        results[arm] = rows
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory() as temp:
        work = Path(temp)
        rows = native(binary,work)
        reference = controls(work)
        if any(arm!=rows for arm in reference.values()):
            raise ValueError("control cases differ from Mizume")
        print(json.dumps(dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),
                              existing_calls=READS,total_budget=LIMIT,mizume=rows,controls=reference),indent=2))


if __name__=="__main__":
    main()
