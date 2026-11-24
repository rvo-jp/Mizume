"""Grade independent, version-matched Rust and C++ libraries using their normal public APIs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from releases import RELEASES, corpus, run_client

HERE = Path(__file__).resolve().parent
RUST = (
    ("1.9.0", "7e8820f5d777f6224dc4be3632222971ac30164d4a258d595640799554ebfd99"),
    ("1.10.1", "1dd624098567895118886609431a7c3b8f516e41d30e0643f03d94592a147e36"),
    ("1.11.0", "d4c87d22b6e3f4a18d4d40ef354e97c90fcb14dd91d7dc0aa9d8a1172ebf7202"),
    ("1.12.0", "f6ccf251212114b54433ec949fd6a7841275f9ada20dddd2f29e9ceea4501493"),
)
CPP = (
    ("70.1", "8d205428c17bf13bb535300669ed28b338a157b1c01ae66d31d0d3e2d47c3fd5"),
    ("72.1", "a2d2d38217092a7ed56635e34467f92f976b370e20182ad325edea6681a71d68"),
    ("74.2", "68db082212a96d6f53e35d60f47d38b962e9f9d207a74cfac78029ae8ff5e08c"),
    ("76.1", "dfacb46bfe4747410472ce3e1144bf28a102feeaa4e3875bac9b4c6cf30f4f3e"),
)


def unpack(archive, digest, root):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
        raise ValueError(f"unexpected archive: {archive}")
    subprocess.run(["tar", "-xf", archive, "-C", root], check=True)


def build_rust(assets, version, digest, root):
    package = f"unicode-segmentation-{version}"
    unpack(assets / (package + ".crate"), digest, root)
    rlib = root / "libunicode_segmentation.rlib"
    subprocess.run(["rustc", "--edition=2018", "-O", "--crate-name", "unicode_segmentation",
                    "--crate-type=rlib", root / package / "src/lib.rs", "-o", rlib], check=True)
    subprocess.run(["rustc", "--edition=2021", "-O", HERE / "rust_client.rs", "--extern",
                    f"unicode_segmentation={rlib}", "-o", root / "client"],
                   env={**os.environ, "LIB_RELEASE": version}, check=True)


def build_cpp(assets, version, digest, root):
    unpack(assets / f"icu4c-{version.replace('.', '_')}-src.tgz", digest, root)
    source = root / "icu/source"
    build = root / "build"
    build.mkdir()
    subprocess.run([source / "configure", "--enable-static", "--disable-shared",
                    "--disable-tests", "--disable-samples"], cwd=build, check=True)
    (build / "lib").mkdir(exist_ok=True)
    for part in ("stubdata", "common"):
        subprocess.run(["make", "-j6", "-C", build / part], check=True)
    subprocess.run(["clang++", "-std=c++17", "-O2", "-I", source / "common", HERE / "icu_client.cpp",
                    build / "lib/libicuuc.a", build / "stubdata/libicudata.a", "-o", root / "client"],
                   check=True)
    major = version.split(".")[0]
    shutil.copyfile(source / f"data/in/icudt{major}l.dat", root / f"icudt{major}l.dat")


def grade(assets, family, selected):
    evidence = HERE.parents[1] / "docs/measurements/utf8proc-grapheme-states.json"
    states = json.loads(evidence.read_text())
    witnesses = {tuple(w["codepoints"]) for diff in states.values()
                 for w in diff["shortest_witnesses"].values()}
    result = {}
    for (lib, ucd, _, test_hash), (version, digest) in zip(RELEASES, RUST if family == "rust" else CPP):
        if selected and selected != version:
            continue
        cases, freq = corpus(assets / f"GraphemeBreakTest-{ucd}.txt", test_hash)
        sequences = sorted(cases.keys() | witnesses)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (build_rust if family == "rust" else build_cpp)(assets, version, digest, root)
            answers = run_client(root / "client", root, version, ucd, sequences,
                                 extra_env={"ICU_DATA": str(root)} if family == "cpp" else {})
        failures = [s for s in cases if cases[s] != answers[s]]
        result[version] = dict(ucd=ucd, compared_to=lib, lines=sum(freq.values()),
                               failed_lines=sum(freq[s] for s in failures),
                               failures=[dict(codepoints=s, expected=cases[s], actual=answers[s])
                                         for s in failures],
                               witnesses=[dict(codepoints=s, actual=answers[s]) for s in sorted(witnesses)])
    if not result:
        raise ValueError("no matching fixed release")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family", choices=["rust", "cpp"])
    parser.add_argument("assets", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--release")
    args = parser.parse_args()
    report = grade(args.assets.resolve(), args.family, args.release)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
