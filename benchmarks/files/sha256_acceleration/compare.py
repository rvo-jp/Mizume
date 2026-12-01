"""Compare ordinary SHA-backed Mizume deliveries with independent Rust CLIs."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT


PRIOR = b"previous output\n"


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def load_tar_reference(study):
    spec = spec_from_file_location("tar_digests_reference", study / "benchmarks/files/tar_member_digests/verify.py")
    reference = module_from_spec(spec)
    spec.loader.exec_module(reference)
    return reference.native_expected


def compare(folder, programs, workload, input_path, expected, repeat):
    result = folder / "result"
    stdout = folder / "stdout"
    stderr = folder / "stderr"
    samples = {name: [] for name in programs}
    names = list(programs)
    output_digest = None
    for count in range(repeat + 1):
        start = count % len(names)
        for name in names[start:] + names[:start]:
            result.write_bytes(PRIOR)
            arguments = [programs[name], input_path]
            if workload != "sha256-file":
                arguments.append(result)
            if workload == "sha256-export":
                arguments.append(expected)
            with stdout.open("wb") as out, stderr.open("wb") as err:
                status, usage = measured(arguments, stdout=out, stderr=err)
            assert (status, stderr.read_bytes()) == (0, b""), (workload, name, status)
            if workload == "sha256-file":
                assert stdout.read_bytes() == expected.encode() + b"\n"
                output_digest = digest(stdout)
            elif workload == "sha256-export":
                assert not stdout.read_bytes() and digest(result) == expected
                output_digest = expected
            else:
                assert not stdout.read_bytes() and result.read_bytes() == expected
                output_digest = sha256(expected).hexdigest()
            if count:
                samples[name].append(usage)
    return {
        "input_bytes": input_path.stat().st_size,
        "input_sha256": digest(input_path),
        "output_sha256": output_digest,
        "implementations": {
            name: {
                "cpu_ms": 1000 * median(r["user_seconds"] + r["system_seconds"] for r in runs),
                "wall_ms": median(r["wall_ns"] for r in runs) / 1_000_000,
                "max_rss_bytes": median(r["max_rss_bytes"] for r in runs),
                "runs": runs,
            }
            for name, runs in samples.items()
        },
    }


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("portable", "native", "rust_file", "rust_export", "rust_tar", "tar_study",
                 "release", "git_tar", "libzip_tar", "release_tar"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    parser.add_argument("--repeat", type=int, default=7)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("repeat must be positive")
    approved_assets = {}
    for line in (args.release / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        expected, name = line.split("  ", 1)
        assert Path(name).name == name
        path = args.release / name
        assert digest(path) == expected
        approved_assets[path] = expected
    assert len(approved_assets) == 2
    sources = (args.git_tar, args.libzip_tar, args.release_tar)
    expected_tar = load_tar_reference(args.tar_study)
    apps = {
        "sha256-file": (ROOT / "apps/sha256-file/digest.component.json", args.rust_file,
                        {**approved_assets, **{path: digest(path) for path in sources}}),
        "sha256-export": (ROOT / "apps/sha256-export/export.component.json", args.rust_export,
                          approved_assets),
        "tar-digests": (args.tar_study / "apps/tar-digests/digests.component.json", args.rust_tar,
                        {path: expected_tar(path)[0] for path in sources}),
    }
    measurements = {}
    compilers = {"mizume_portable": args.portable, "mizume_native": args.native}
    with TemporaryDirectory(prefix="mizume-sha-lowering-") as folder:
        scratch = Path(folder).resolve()
        for app, (component, rust, inputs) in apps.items():
            directory = scratch / app
            directory.mkdir()
            programs, graphs, retained = {}, {}, {}
            for kind, compiler in compilers.items():
                target = directory / kind
                target.mkdir()
                graph = target / "program.spg.json"
                receipt = publish_component(compiler, graph, component)
                programs[kind] = target / app
                graphs[kind] = digest(graph)
                retained[kind] = len(receipt["verified_requirements"])
            assert len(set(graphs.values())) == len(set(retained.values())) == 1
            programs["rust"] = rust
            measurements[app] = {
                "graph_sha256": graphs["mizume_native"],
                "retained_examples": retained["mizume_native"],
                "binary_sha256": {name: digest(binary) for name, binary in programs.items()},
                "workloads": {
                    path.name: compare(directory, programs, app, path, expected, args.repeat)
                    for path, expected in inputs.items()
                },
            }
    print(json.dumps({
        "repeat": args.repeat,
        "compiler_sha256": {name: digest(compiler) for name, compiler in compilers.items()},
        "applications": measurements,
    }, indent=2))


if __name__ == "__main__":
    main()
