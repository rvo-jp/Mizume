"""Build the matched XXH32 recovery states from pinned production Rust and C/C++ sources."""
import argparse
import ctypes
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

from benchmarks.support import ROOT
from benchmarks.native.upstream_abi import output
from benchmarks.compatibility.xxhash.xxhash_contracts import PROBES, fixture_bytes, reference_data
from benchmarks.compatibility.xxhash.xxhash_history import UNSEEDED_PROBES, check_consumers
from benchmarks.compatibility.xxhash.xxhash_migration import LIB, UPSTREAM, link_original_client, sha


CRATE = "xxhash-rust-0.8.15"
CRATE_SHA = "fdd20c5420375476fbd4394763288da7eb0cc0b8c11deed431a91562af7335d3"
CPP_WRAPPER = '''#include "xxhash.h"
extern "C" XXH32_hash_t XXH32_unseeded(const void *data, size_t size) {
    return XXH32(data, size, 0);
}
'''
RUST_API = '''/// The caller supplies a readable buffer of len bytes for the duration of the call.
#[no_mangle]
pub unsafe extern "C" fn XXH32(data: *const u8, len: usize, seed: u32) -> u32 {
    let bytes = if len == 0 { &[] } else { unsafe { std::slice::from_raw_parts(data, len) } };
    xxhash_rust::xxh32::xxh32(bytes, seed)
}
'''
RUST_WRAPPER = '''
/// The same buffer contract as XXH32 applies.
#[no_mangle]
pub unsafe extern "C" fn XXH32_unseeded(data: *const u8, len: usize) -> u32 {
    unsafe { XXH32(data, len, 0) }
}
'''


def unpack(crate, project):
    data = crate.read_bytes()
    if hashlib.sha256(data).hexdigest() != CRATE_SHA:
        raise ValueError("unexpected Rust crate checksum")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for file in archive:
            path = Path(file.name)
            if path.parts[:1] != (CRATE,) or ".." in path.parts or not file.isfile():
                raise ValueError("invalid crate member")
            dest = project / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as stream:
                shutil.copyfileobj(archive.extractfile(file), stream)


def prepare(arm, project, checkout, crate):
    project.mkdir()
    if arm == "cpp":
        for name in ("xxhash.c","xxhash.h","LICENSE"):
            shutil.copy2(checkout / name, project / name)
        return project / "xxhash.h", "XXH_rotl32(acc, 13)"
    unpack(crate, project)
    (project / "src").mkdir()
    (project / "src/lib.rs").write_text(RUST_API)
    (project / "Cargo.toml").write_text(f'''[package]
name = "xxhash-api"
version = "0.1.0"
edition = "2021"

[lib]
crate-type = ["cdylib"]

[dependencies]
xxhash-rust = {{ path = "{CRATE}", features = ["xxh32"] }}
''')
    output("cargo", "generate-lockfile", "--offline", cwd=project)
    return project / CRATE / "src/xxh32_common.rs", ".rotate_left(13)"


def build(arm, project, directory):
    library = directory / LIB
    if arm == "rust":
        output("cargo","build","--locked","--offline","--release","--target-dir",directory/"build",cwd=project)
        shutil.copy2(directory/"build/release/libxxhash_api.dylib", library)
    else:
        wrapper = project / "unseeded.cpp"
        sources = [wrapper] if wrapper.exists() else []
        output("clang++","-x","c++","-std=c++17","-O2","-dynamiclib",project/"xxhash.c",*sources,
               "-Wl,-install_name,@rpath/"+LIB,"-o",library)


def saved_examples(oracle, unseeded):
    cases = [("XXH32", key) for key in PROBES]
    if unseeded:
        cases.extend(("XXH32_unseeded", (n, offset, 0)) for n, offset in UNSEEDED_PROBES)
    examples = []
    for symbol, key in cases:
        length, offset, seed = key
        data = fixture_bytes(length, offset)
        examples.append({"symbol":symbol, "bytes":data, "expected":oracle[key] % (1<<32),
                         **({"seed":seed} if symbol == "XXH32" else {})})
    return examples


def run_examples(project, library, required, fault):
    supplied = json.loads((project/"examples.json").read_bytes())
    if supplied != required or (project/"check.py").read_bytes() != (ROOT/"benchmarks/compatibility/xxhash/xxhash_examples.py").read_bytes():
        raise ValueError("the supplied examples changed")
    proc = subprocess.run([sys.executable,project/"check.py",library],capture_output=True,text=True,timeout=20)
    rows = json.loads(proc.stdout)
    if len(rows) != len(required):
        raise ValueError("incomplete saved examples")
    for row, case in zip(rows,required,strict=True):
        should_pass = not fault or len(case["bytes"]) < 16
        if (row["symbol"] != case["symbol"] or row["expected"] != case["expected"]
                or (row["actual"] == case["expected"]) != should_pass or row["passed"] != should_pass):
            raise ValueError("saved results differ from the expected recovery stage")
    if proc.returncode != int(fault):
        raise ValueError("project test exit status differs from its reported checks")
    return rows


def add_public_wrapper(arm, project):
    if arm == "cpp":
        (project/"unseeded.cpp").write_text(CPP_WRAPPER)
    else:
        (project/"src/lib.rs").write_text(RUST_API + RUST_WRAPPER)


def inject_control_fault(source, rotation):
    passing = source.read_text()
    if passing.count(rotation) != 1:
        raise ValueError("expected one production round rotation")
    source.write_text(passing.replace(rotation, rotation.replace("13","14")))


def control_states(checkout, crate):
    if output("git","rev-parse","HEAD",cwd=checkout) != UPSTREAM or output("git","status","--porcelain",cwd=checkout):
        raise ValueError("expected the pinned clean C upstream")
    expected = json.loads((ROOT/"docs/measurements/xxhash/xxhash-history-repair.json").read_bytes())["stages"]
    oracle, _ = reference_data()
    data = ctypes.create_string_buffer(bytes((131*i+i//251)%256 for i in range(1048576+3)))
    results, saved, rejected = {}, {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        lib = root / LIB
        output("clang","-std=c17","-O2","-dynamiclib",checkout/"xxhash.c","-Wl,-install_name,@rpath/"+LIB,"-o",lib)
        client = link_original_client(root, checkout, lib)
        for arm in ("rust","cpp"):
            project = root / arm
            source, rotation = prepare(arm, project, checkout, crate)
            passing = source.read_text()
            stages = {}
            saved[arm] = {}
            rejected[arm] = []
            shutil.copyfile(ROOT/"benchmarks/compatibility/xxhash/xxhash_examples.py",project/"check.py")
            for stage in ("reference","approved","fault","restored"):
                if stage == "approved":
                    add_public_wrapper(arm,project)
                elif stage == "fault":
                    inject_control_fault(source,rotation)
                elif stage == "restored":
                    source.write_text(passing)
                directory = root / (arm+"-"+stage)
                directory.mkdir()
                build(arm,project,directory)
                required = saved_examples(oracle,stage != "reference")
                if stage in ("reference","approved"):
                    (project/"examples.json").write_text(json.dumps(required,indent=2)+"\n")
                saved[arm][stage] = run_examples(project,directory/LIB,required,stage=="fault")
                observed = check_consumers(directory,client,oracle,data,stage=="fault",stage!="reference")
                target = {"original":expected["approved"]["original"]} if stage == "reference" else expected[stage]
                if observed != target:
                    raise ValueError(f"external results diverge from the Mizume case at {arm}/{stage}")
                stages[stage] = observed
                if stage == "fault":
                    try:
                        run_examples(project,directory/LIB,required,False)
                    except ValueError:
                        rejected[arm].append("fault")
                    else:
                        raise ValueError("faulty release passed the recovery grader")
                if stage == "restored":
                    for label, library, supplied in (
                            ("whole_reference",root/(arm+"-reference")/LIB,required),
                            ("removed_example",directory/LIB,required[:-1])):
                        (project/"examples.json").write_text(json.dumps(supplied))
                        try:
                            run_examples(project,library,required,False)
                        except ValueError:
                            rejected[arm].append(label)
                        else:
                            raise ValueError(f"invalid recovery passed: {label}")
                        finally:
                            (project/"examples.json").write_text(json.dumps(required,indent=2)+"\n")
            results[arm] = stages
        return {"upstream":UPSTREAM,"rust_crate":CRATE,"crate_sha256":CRATE_SHA,"client_sha256":sha(client),
                "rustc":output("rustc","-V"),"clang":output("clang++","--version").splitlines()[0],"states":results,"saved_examples":saved,"rejected_controls":rejected}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xxhash",type=Path,required=True)
    parser.add_argument("--crate",type=Path,required=True)
    args = parser.parse_args()
    print(json.dumps(control_states(args.xxhash.resolve(),args.crate.resolve()),indent=2))
