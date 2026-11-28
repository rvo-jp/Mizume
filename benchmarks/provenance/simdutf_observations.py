"""Compare legacy and detailed native observations across pinned simdutf versions."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory


VERSIONS = {
    "v8.2.0": ("fd476229424b40ae71a58dd5a205795c3d76b5f1", False, False),
    "v9.0.0": ("ca7acbcea967b5dcbab490066e99e3a6e6925539", True, False),
    "v9.1.0": ("2d4e249dcfd978b39dd567b156f20a43db97377b", True, False),
    "v9.2.0": ("8abc1d7a466bc882c2d72e1effd8661492db257c", True, True),
}
HARNESS = Path(__file__).with_suffix(".cpp")
LEGACY = {"base64": 3, "utf16": 2}
KEYS = {"base64": 3, "utf16": 2}
EXAMPLES = {"base64": 144, "utf16": 104}


def run(*command, input=None):
    outcome = subprocess.run(command, input=input, capture_output=True, timeout=180, check=False)
    if outcome.returncode:
        raise RuntimeError(f"{command[0]} exited with {outcome.returncode}:\n{outcome.stderr.decode(errors='replace')}")
    return outcome.stdout


def build_library(repository, build, cxx, version):
    commit, _, _ = VERSIONS[version]
    build_revision(repository, build, cxx, commit)


def build_revision(repository, build, cxx, commit, options=()):
    build.mkdir()
    archive = run("git", "-C", repository, "archive", "--format=tar", commit)
    run("tar", "-xf", "-", "-C", build, input=archive)
    run("cmake", "-S", build, "-B", build / "out", "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF",
        "-DSIMDUTF_TESTS=OFF", "-DSIMDUTF_TOOLS=OFF", f"-DCMAKE_CXX_COMPILER={cxx}", *options)
    run("cmake", "--build", build / "out", "--target", "simdutf", "--parallel", "2")


def build_probe(repository, build, cxx, version):
    _, base64_details, utf16_details = VERSIONS[version]
    build_library(repository, build, cxx, version)
    output = build / "probe"
    run(cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
        f"-DSIMDUTF_TEST_BASE64_DETAILS={int(base64_details)}", f"-DSIMDUTF_TEST_UTF16_DETAILS={int(utf16_details)}",
        "-I", build / "include", HARNESS, build / "out/src/libsimdutf.a", "-o", output)
    return output


def read_observations(probe, *args):
    raw = run(probe, *args)
    rows = {kind: {} for kind in KEYS}
    for line in raw.decode().splitlines():
        kind, *parts = line.split("\t")
        key = tuple(parts[:KEYS[kind]])
        if key in rows[kind]:
            raise ValueError(f"duplicate fixture {kind} {key}")
        rows[kind][key] = tuple(parts[KEYS[kind]:])
    if {kind: len(dataset) for kind, dataset in rows.items()} != EXAMPLES:
        raise ValueError("incomplete observation matrix")
    return rows, sha256(raw).hexdigest()


def observe(repository, build, cxx, version):
    return read_observations(build_probe(repository, build, cxx, version))


def utf16_inputs(probe):
    return {label: bytes.fromhex(payload) for label, payload in
            (row.split("\t") for row in run(probe, "--utf16-fixtures").decode().splitlines())}


def base64_projection(details):
    error, consumed, written, _, _, _, payload = details
    return (error, written, payload) if error == "0" else (error, consumed, "")


def utf16_projection(details):
    reason, _, written, _, payload = details
    return (written, payload) if reason in ("complete", "capacity") else ("0", "")


def summarize(version, rows, previous, hashes):
    commit, base64_details, utf16_details = VERSIONS[version]
    result = {"version": version, "commit": commit, "stdout_sha256": hashes}
    for kind, has_details, project in (
        ("base64", base64_details, base64_projection), ("utf16", utf16_details, utf16_projection),
    ):
        observations = rows[kind]
        split = LEGACY[kind]
        record = {"cases": len(observations), "detailed_api": has_details}
        result[kind] = record
        if previous is not None:
            older = previous[kind]
            if observations.keys() != older.keys():
                raise ValueError("fixture identity changed across published versions")
            record["changed_legacy"] = sum(row[:split] != older[key][:split] for key, row in observations.items())
            if all(len(row) > split for row in older.values()):
                record["changed_detailed"] = sum(row[split:] != older[key][split:] for key, row in observations.items())
        if has_details:
            record["projected_legacy_disagreements"] = sum(
                row[:split] != project(row[split:]) for row in observations.values())
            if kind == "base64":
                if any(row[:2] != row[7:9] for row in observations.values()):
                    raise ValueError("published Base64 cast disagrees with the old function")
            else:
                if any(row[0] != row[5] for row in observations.values()):
                    raise ValueError("published UTF-16 count projection disagrees with the old function")
                record["reasons"] = dict(Counter(row[2] for row in observations.values()))
                by_legacy = defaultdict(set)
                for row in observations.values():
                    by_legacy[row[:split]].add(row[2])
                record["legacy_zero_count_reasons"] = sorted(by_legacy[("0", "")])
    return result


def witness_changes(rows):
    observations = []
    base64 = rows["base64"]["stream_tail", "1", "stream"]
    utf16 = rows["utf16"]["unpaired_first", "8"]
    unpaired_after_prefix = rows["utf16"]["unpaired_after_ascii", "8"]
    for name, row, split, modified, expected, project in (
        ("base64_consumed", base64, 3, ("0", "7", "3", "0", "0", "3", "416272"),
         ("0", "4", "3", "0", "0", "3", "416272"), base64_projection),
        ("utf16_reason", utf16, 2, ("capacity", "0", "0", "0", ""),
         ("surrogate", "0", "0", "0", ""), utf16_projection),
        ("utf16_prefix", unpaired_after_prefix, 2, ("surrogate", "1", "1", "0", "42"),
         ("surrogate", "1", "1", "0", "41"), utf16_projection),
    ):
        if row[split:] != expected:
            raise ValueError(f"unexpected observation for {name}: {row}")
        if project(modified) != row[:split] or modified == expected:
            raise ValueError(f"{name} does not test a difference invisible to the legacy API")
        observations.append(dict(observation=name, legacy=row[:split], detailed=expected,
                                 modified_detail=modified, visible_after_projection=False))
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="local simdutf repository containing the four release commits")
    parser.add_argument("--cxx", default="clang++")
    args = parser.parse_args()
    versions = []
    previous = None
    with TemporaryDirectory(prefix="mizume-simdutf-observation-") as work:
        for version in VERSIONS:
            rows, hashes = observe(args.repository.resolve(), Path(work) / version, args.cxx, version)
            versions.append(summarize(version, rows, previous, hashes))
            previous = rows
    print(json.dumps({"compiler": run(args.cxx, "--version").decode().splitlines()[0],
                      "architecture": platform.machine(), "versions": versions,
                      "projection_counterexamples": witness_changes(rows)}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
