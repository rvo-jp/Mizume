"""Compare the delivered digest CLI and a locked Rust reference on the same bytes."""

from argparse import ArgumentParser
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.files.sha256.verify import COMPONENT, digest
from benchmarks.native.native_process import measured


def median_ms(samples):
    return {
        "cpu_ms": median(
            sample["user_seconds"] + sample["system_seconds"] for sample in samples
        ) * 1000,
        "wall_ms": median(sample["wall_ns"] for sample in samples) / 1_000_000,
        "max_rss_bytes": median(sample["max_rss_bytes"] for sample in samples),
    }


def compare_processes(scratch, implementations, sources, repeat):
    workloads = {}
    for source in sources:
        expected = digest(source).encode()
        samples = {name: [] for name in implementations}
        for index in range(repeat + 1):
            names = list(implementations)
            offset = index % len(names)
            for name in names[offset:] + names[:offset]:
                output_path, error_path = scratch / "out", scratch / "err"
                with output_path.open("wb") as out, error_path.open("wb") as err:
                    code, stat = measured([*implementations[name], source],
                                          stdout=out, stderr=err)
                output, errors = output_path.read_bytes(), error_path.read_bytes()
                if name == "system_shasum":
                    assert len(output.splitlines()) == 1, output
                    output = output.split(maxsplit=1)[0] + b"\n"
                assert (code, output, errors) == (0, expected + b"\n", b""), (
                    name, code, source, output, errors
                )
                if index:
                    samples[name].append(stat)
        workloads[source.name] = {
            "bytes": source.stat().st_size, "sha256": expected.decode(),
            "implementations": {name: {"median": median_ms(values), "runs": values}
                                for name, values in samples.items()},
        }
    return workloads


def compare(compiler, rust, sources, repeat):
    with TemporaryDirectory(prefix="mizume-sha256-comparison-") as tmp:
        scratch = Path(tmp).resolve()
        publish_component(compiler, scratch / "current.spg.json", COMPONENT)
        native = scratch / "sha256-file"
        implementations = {
            "mizume": [native], "rust_sha2": [rust],
            "system_shasum": ["/usr/bin/shasum", "-a", "256"],
        }
        return {"compiler_sha256": digest(compiler), "native_sha256": digest(native),
                "rust_sha256": digest(rust), "repeat": repeat,
                "workloads": compare_processes(scratch, implementations, sources, repeat)}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda s: Path(s).resolve())
    parser.add_argument("rust", type=lambda s: Path(s).resolve())
    parser.add_argument("sources", nargs="+", type=lambda s: Path(s).resolve())
    parser.add_argument("--repeat", type=int, default=7)
    args = parser.parse_args()
    if args.repeat <= 0:
        parser.error("repeat must be positive")
    print(json.dumps(compare(args.compiler, args.rust, args.sources, args.repeat), indent=2))


if __name__ == "__main__":
    main()
