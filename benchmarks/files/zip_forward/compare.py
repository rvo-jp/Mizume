"""Grade three staged ZIP writers on independently decoded named files."""

from argparse import ArgumentParser
from hashlib import file_digest
import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory, TemporaryFile
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def publish(binary, destination, archive_pin):
    destination.mkdir()
    graph = destination / "archive.spg.json"
    with patch.dict(os.environ):
        os.environ.pop("MIZUME_APPROVED_CRC32_ARCHIVE", None)
        if archive_pin:
            os.environ["MIZUME_APPROVED_CRC32_ARCHIVE"] = archive_pin
        receipt = publish_component(binary, graph, ROOT / "apps/zip-store/store.component.json")
    return destination / "zip-store", digest(graph), receipt


def fixtures(source, sample, cases):
    data = source.read_bytes()
    for label, repeat in cases:
        with sample.open("wb") as stream:
            for _ in range(repeat):
                stream.write(data)
        yield label, sample, sample.stat().st_size, digest(sample)


def grade(archive, member, size, expected):
    assert archive.stat().st_size == size + 114 + 2 * len(member.encode()), archive
    with ZipFile(archive) as container:
        item, = container.infolist()
        assert (item.filename, item.file_size, item.compress_type) == (member, size, ZIP_STORED)
        assert item.flag_bits & 8
        with container.open(item) as stream:
            assert file_digest(stream, "sha256").hexdigest() == expected
    return digest(archive)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("rust", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("source_sha256")
    parser.add_argument("archives", type=Path)
    parser.add_argument("archive_pin")
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--portable", type=Path)
    parser.add_argument("--implementation", choices=["aarch64_ieee", "slicing_by_8", "aarch64_dispatch"])
    args = parser.parse_args()
    assert args.rounds >= 3
    assert digest(args.source) == args.source_sha256
    assert digest(args.archives / f"{args.archive_pin}.a") == args.archive_pin
    with TemporaryDirectory(prefix="mizume-zip-compare-") as temporary:
        root = Path(temporary).resolve()
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(args.archives.resolve())}):
            pure, snapshot, pure_receipt = publish(args.compiler, root / "pure", None)
            fast, fast_snapshot, fast_receipt = publish(args.compiler, root / "fast", args.archive_pin)
        assert fast_snapshot == snapshot
        assert "crc32" not in pure_receipt
        assert fast_receipt["crc32"]["archive_sha256"] == args.archive_pin
        builtin = pure_receipt.get("crc32_builtin")
        programs = {}
        if args.implementation:
            assert builtin and builtin["implementation"] == args.implementation, pure_receipt
        if args.prior:
            prior, prior_snapshot, prior_receipt = publish(args.prior, root / "prior", None)
            assert prior_snapshot == snapshot and builtin and "crc32_builtin" not in prior_receipt
            programs["mizume_spg"] = prior
        if args.portable:
            portable, portable_snapshot, portable_receipt = publish(args.portable, root / "portable", None)
            assert portable_snapshot == snapshot
            assert portable_receipt["crc32_builtin"]["implementation"] == "slicing_by_8"
            programs["mizume_portable_table"] = portable
        programs["mizume_builtin" if builtin else "mizume_spg"] = pure
        executables = dict(programs, mizume_pinned_zlib=fast, rust_zip=args.rust)
        destination = root / "result.zip"
        member = "運行日.csv"
        rows = []
        for label, source, size, expected in fixtures(args.source, root / "input.csv", [("vbb", 1), ("vbb_x64", 64)]):
            names = list(executables)
            measurements = {name: [] for name in names}
            archives = {name: set() for name in names}
            for index in range(args.rounds + 1):
                shift = index % len(names)
                for name in names[shift:] + names[:shift]:
                    destination.write_bytes(b"previous visible output")
                    with TemporaryFile() as errors:
                        result, usage = measured(
                            [executables[name], source, destination, member], stderr=errors, timeout=30,
                        )
                        errors.seek(0)
                        assert result == 0 and not errors.read(), (name, result)
                    archives[name].add(grade(destination, member, size, expected))
                    if index:
                        measurements[name].append({
                            "cpu_ms": round(1000 * (usage["user_seconds"] + usage["system_seconds"]), 3),
                            "wall_ms": usage["wall_ns"] / 1_000_000,
                            "max_rss_bytes": usage["max_rss_bytes"],
                        })
            assert all(archives[name] == archives["mizume_pinned_zlib"] for name in programs)
            for hashes in archives.values():
                assert len(hashes) == 1, hashes
            rows.append(dict(label=label, input_bytes=size, input_sha256=expected,
                             archive_sha256={name: next(iter(hashes)) for name, hashes in archives.items()},
                             measurements=measurements,
                             median={name: {key: median(item[key] for item in values) for key in values[0]}
                                     for name, values in measurements.items()}))
        print(json.dumps(dict(rounds=args.rounds, snapshot_sha256=snapshot, crc32=fast_receipt["crc32"],
                              builtin=builtin,
                              binary_sha256={name: digest(binary) for name, binary in executables.items()},
                              inputs=rows), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
