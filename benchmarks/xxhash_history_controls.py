"""Build the matched XXH32 recovery states from pinned production Rust and C/C++ sources."""
import argparse
import ctypes
import hashlib
import io
import json
from pathlib import Path
import shutil
import tarfile
import tempfile

from api_migration import ROOT
from upstream_abi import output
from xxhash_contracts import reference_data
from xxhash_history import check_consumers
from xxhash_migration import LIB, UPSTREAM, link_original_client, sha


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


def control_states(checkout, crate):
    if output("git","rev-parse","HEAD",cwd=checkout) != UPSTREAM or output("git","status","--porcelain",cwd=checkout):
        raise ValueError("expected the pinned clean C upstream")
    expected = json.loads((ROOT/"docs/measurements/xxhash-history-repair.json").read_bytes())["stages"]
    oracle, _ = reference_data()
    data = ctypes.create_string_buffer(bytes((131*i+i//251)%256 for i in range(1048576+3)))
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        lib = root / LIB
        output("clang","-std=c17","-O2","-dynamiclib",checkout/"xxhash.c","-Wl,-install_name,@rpath/"+LIB,"-o",lib)
        client = link_original_client(root, checkout, lib)
        for arm in ("rust","cpp"):
            project = root / arm
            source, rotation = prepare(arm, project, checkout, crate)
            passing = source.read_text()
            if passing.count(rotation) != 1:
                raise ValueError("expected one production round rotation")
            stages = {}
            for stage in ("reference","approved","fault","restored"):
                if stage == "approved":
                    if arm == "cpp":
                        (project/"unseeded.cpp").write_text(CPP_WRAPPER)
                    else:
                        (project/"src/lib.rs").write_text(RUST_API + RUST_WRAPPER)
                elif stage == "fault":
                    source.write_text(passing.replace(rotation, rotation.replace("13","14")))
                elif stage == "restored":
                    source.write_text(passing)
                directory = root / (arm+"-"+stage)
                directory.mkdir()
                build(arm,project,directory)
                observed = check_consumers(directory,client,oracle,data,stage=="fault",stage!="reference")
                target = {"original":expected["approved"]["original"]} if stage == "reference" else expected[stage]
                if observed != target:
                    raise ValueError(f"external results diverge from the Coctra case at {arm}/{stage}")
                stages[stage] = observed
            results[arm] = stages
        return {"upstream":UPSTREAM,"rust_crate":CRATE,"crate_sha256":CRATE_SHA,"client_sha256":sha(client),
                "rustc":output("rustc","-V"),"clang":output("clang++","--version").splitlines()[0],"states":results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xxhash",type=Path,required=True)
    parser.add_argument("--crate",type=Path,required=True)
    args = parser.parse_args()
    print(json.dumps(control_states(args.xxhash.resolve(),args.crate.resolve()),indent=2))
