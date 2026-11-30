"""Compare footer bytes with Arrow, and time two exact-range native producers."""
from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq

from benchmarks.native.native_process import measured


def digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def compare(source, programs):
    original = pq.read_metadata(source)
    with TemporaryDirectory() as directory:
        target = Path(directory) / "footer"
        hashes = []
        for binary in programs.values():
            result = run([binary, source, target], capture_output=True, check=True, timeout=5)
            assert not result.stdout and not result.stderr
            raw = target.read_bytes()
            assert original.serialized_size == len(raw)
            envelope = b"PAR1" + raw + len(raw).to_bytes(4, "little") + b"PAR1"
            assert original.equals(pq.read_metadata(pa.BufferReader(envelope)))
            hashes.append(sha256(raw).hexdigest())
        assert len(set(hashes)) == 1
        trials = {name: [] for name in programs}
        for index in range(16):
            order = list(programs)
            for name in order if index % 2 == 0 else reversed(order):
                code, timing = measured([programs[name], source, target], timeout=5)
                assert code == 0
                if index:
                    trials[name].append({
                        "cpu_ms": (timing["system_seconds"] + timing["user_seconds"]) * 1000,
                        "wall_ms": timing["wall_ns"] / 1_000_000,
                        "max_rss_bytes": timing["max_rss_bytes"],
                    })
    return {
        "source_sha256": digest(source),
        "file_bytes": source.stat().st_size,
        "metadata_sha256": hashes[0],
        "metadata_bytes": original.serialized_size,
        "rows": original.num_rows,
        "row_groups": original.num_row_groups,
        "columns": original.num_columns,
        "trials": trials,
        "medians": {name: {key: median(row[key] for row in samples) for key in samples[0]}
                    for name, samples in trials.items()},
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("cpp", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("inputs", type=Path, nargs="+")
    arguments = parser.parse_args()
    programs = {"mizume": arguments.mizume.resolve(), "cpp": arguments.cpp.resolve()}
    result = {
        "arrow_version": pa.__version__,
        "executables_sha256": {name: digest(program) for name, program in programs.items()},
        "inputs": {source.name: compare(source.resolve(), programs) for source in arguments.inputs},
    }
    arguments.result.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
