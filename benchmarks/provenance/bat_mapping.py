"""Replay the old bat mapping tests under suffix addition and compare two later upstream lookup changes."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

BASE = "c14ce4f7caa36fe524975c51f7aae3d5a852d1f9"
INSTANCE = "sharkdp__bat-2260"
MAPPING = "src/syntax_mapping.rs"
SUFFIX = "src/syntax_mapping/ignored_suffixes.rs"
PATCH_DIGESTS = {
    "upstream": "2c7ab4304c992a9c0546e987cca025a79c2397e7ccfa9936ad7d34ffea380839",
    "submission": "38c8bbfd9ecb5d41e17cb3d4303e1ff1971fae00825dc61fc0adb4a798ec5dac",
}
LATER = (
    ("c83792cfba41", "7d089ab15976bf51677a90e15a857ffff6f9b58fc3e752a0d4f83a45510e155d"),
    ("4cbcb2fdbfba", "167107314566d7284227b89e527be21b3d85b120f8e9ba98fff335155223fbd4"),
)
MANIFEST = """[package]
name = "bat_mapping_probe"
version = "0.1.0"
edition = "2018"

[dependencies]
globset = "=0.4.9"
"""
# Every original assertion still executes. Compare mapping targets prior to rendering.
DRIVER = r'''
mod error { pub type Result<T> = std::result::Result<T, globset::Error>; }
mod syntax_mapping;
use syntax_mapping::{MappingTarget, SyntaxMapping};

fn observe<'a>(map: &SyntaxMapping<'a>, path: &str) -> Option<MappingTarget<'a>> {
    let original = map.get_syntax_for(path);
    let mut configured = map.clone();
    configured.insert_ignored_suffix(".example");
    configured.insert_ignored_suffix(".extra");
    for (label, suffix) in [("once", ".example"), ("twice", ".extra.example")] {
        let decorated = format!("{}{}", path, suffix);
        let fallback = configured.get_syntax_for(&decorated);
        let mut explicit = configured.clone();
        explicit.insert(&decorated, MappingTarget::MapTo("Explicit")).unwrap();
        let exception = explicit.get_syntax_for(&decorated);
        eprintln!("OBS\t{}\t{:?}\t{}\t{:?}\t{:?}", path, original, label, fallback, exception);
    }
    original
}

#[test]
fn requested_mapping() {
    let mut map = SyntaxMapping::empty();
    map.insert("*.demo", MappingTarget::MapTo("YAML")).unwrap();
    assert_eq!(observe(&map, "foo.demo"), Some(MappingTarget::MapTo("YAML")));
}

#[test]
fn later_name_cases() {
    let mut map = SyntaxMapping::empty();
    map.insert("to", MappingTarget::MapTo("Parent")).unwrap();
    map.insert_ignored_suffix(".custom");
    for name in ["~", ".bak", ".custom", "~.bak", ".~", "..bak", "..custom", "...bak"] {
        let target = map.get_syntax_for(std::path::Path::new("/path/to").join(name));
        eprintln!("NAME\t{}\t{:?}", name, target);
    }
}

fn main() {}
'''


def registry_packages(lock):
    entries = re.findall(r'\[\[package\]\]\s+name = "([^"]+)"\s+version = "([^"]+)"'
                         r'\s+source = "registry\+[^"]+"\s+checksum = "([^"]+)"', lock)
    return set(entries)


def native(work, original_lock, source, suffix, patch, later_hunks, fetch):
    (work / "src/syntax_mapping").mkdir(parents=True)
    (work / "Cargo.toml").write_text(MANIFEST)
    (work / "Cargo.lock").write_text(original_lock)
    mapping = work / MAPPING
    mapping.write_text(source)
    (work / SUFFIX).write_text(suffix)
    if patch:
        subprocess.run(["git", "apply", "--include=" + MAPPING, "-"], cwd=work, input=patch,
                       text=True, check=True)
        if mapping.read_text() == source:
            raise ValueError("patch was not applied")
    for hunk in later_hunks:
        lines = hunk.splitlines()[1:]
        old = "\n".join(line[1:] for line in lines if line.startswith((" ", "-")))
        new = "\n".join(line[1:] for line in lines if line.startswith((" ", "+")))
        code = mapping.read_text()
        if code.count(old) != 1:
            raise ValueError("cannot project the later lookup change unambiguously")
        mapping.write_text(code.replace(old, new))
    implementation, marker, tests = mapping.read_text().partition("#[test]")
    if source.partition("#[test]")[2] != tests or not marker:
        raise ValueError("compare the same original test suite")
    tests, count = re.subn(r'\bmap\.get_syntax_for\(("[^"]+")\)', r'crate::observe(&map, \1)', tests)
    if count != 6:
        raise ValueError("review coverage of the old assertions")
    mapping.write_text(implementation + marker + tests)
    (work / "src/main.rs").write_text(DRIVER)
    if fetch:
        subprocess.run(["cargo", "fetch", "--quiet"], cwd=work, check=True)
    run = subprocess.run(["cargo", "test", "--offline", "--quiet", "--", "--nocapture", "--test-threads=1"],
                         cwd=work, capture_output=True, text=True)
    if run.returncode:
        raise RuntimeError(run.stderr + run.stdout)
    if "7 passed" not in run.stdout:
        raise ValueError("original unit tests and request example must execute")
    locked = registry_packages((work / "Cargo.lock").read_text())
    if not locked or not locked <= registry_packages(original_lock):
        raise ValueError("dependency version or checksum differs from the historical lock")
    obs, names = {}, {}
    for line in run.stderr.splitlines():
        if line.startswith("NAME\t"):
            _, name, result = line.split("\t")
            names[name] = result
        if line.startswith("OBS\t"):
            _, path, expected, label, result, exception = line.split("\t")
            key = (path, expected, label)
            if key in obs:
                raise ValueError("ambiguous observation")
            obs[key] = (result, exception)
    if len(obs) != 2*(count+1) or len(names) != 8:
        raise ValueError("missing original or derived example")
    return obs, names


def report(root, fetch=False):
    tasks = json.loads((root / "bat-tasks.json").read_bytes())
    task, = [r["row"] for r in tasks["rows"] if r["row"]["instance_id"] == INSTANCE]
    if task["base_commit"] != BASE:
        raise ValueError("different base")
    submission = json.loads((root / (INSTANCE + ".traj.json")).read_bytes())
    patches = {"old": "", "upstream": task["patch"], "submission": submission["info"]["submission"]}
    for variant, digest in PATCH_DIGESTS.items():
        if hashlib.sha256(patches[variant].encode()).hexdigest() != digest:
            raise ValueError("review changed patch before replay")
    with tarfile.open(root / (BASE + ".tar.gz")) as tar:
        def read(path):
            return tar.extractfile("bat-" + BASE + "/" + path).read().decode()
        lock, source, suffix = map(read, ("Cargo.lock", MAPPING, SUFFIX))
    later_hunks = []
    for sha, digest in LATER:
        commit = json.loads((root / f"bat-{sha}.json").read_bytes())
        change, = [f for f in commit["files"] if f["filename"] == MAPPING]
        hunk = change["patch"].split("\n@@ ", 1)[0]
        if not commit["sha"].startswith(sha) or hashlib.sha256(hunk.encode()).hexdigest() != digest:
            raise ValueError("review later lookup hunk")
        later_hunks.append(hunk)
    runs, name_results = {}, {}
    with tempfile.TemporaryDirectory() as temp:
        stages = [(version, patch, []) for version, patch in patches.items()]
        stages += [(sha, patches["upstream"], later_hunks[:i]) for i,(sha, _) in enumerate(LATER, 1)]
        for version, patch, hunks in stages:
            runs[version], name_results[version] = native(Path(temp) / version, lock, source, suffix,
                                                          patch, hunks, fetch and version == "old")
    if any(run.keys() != runs["old"].keys() for run in runs.values()):
        raise ValueError("original mapping results differ across versions")
    rows = []
    matches = Counter()
    for key in sorted(runs["old"]):
        path, original, decoration = key
        outcomes = {}
        for version, run in runs.items():
            fallback, direct = run[key]
            outcomes[version] = fallback
            if direct != 'Some(MapTo("Explicit"))':
                raise ValueError("explicit original-name mapping was lost")
            matches[version] += fallback == original
        rows.append(dict(path=path, original=original, decoration=decoration, fallback=outcomes))
    different = [row for row in rows if row["fallback"]["upstream"] != row["fallback"]["submission"]]
    # Prefer the shorter decoration, then the shortest path and original target.
    witness = min(different, key=lambda r: (r["decoration"] != "once", len(r["path"]), len(r["original"])))
    return dict(base=BASE, patch_sha256=PATCH_DIGESTS, projected_hunks_sha256=dict(LATER), inputs=len(rows),
                later_name_cases=name_results,
                different=len(different), shortest_witness=witness,
                explicit_mapping_preserved_per_version=len(rows), suffix_matches_original=matches, cases=rows)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--fetch", action="store_true", help="fetch missing locked dependencies before the offline run")
    args = cli.parse_args()
    print(json.dumps(report(args.root, args.fetch), indent=2, sort_keys=True))
