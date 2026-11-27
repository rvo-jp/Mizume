"""Expose a stale join proof when the producer adds a state field."""

import argparse
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.compatibility.crc32c_table_proof import ok
from benchmarks.file_folds.derive_finite_join import CAPACITY, EMBEDDED_LIMIT, seed
from benchmarks.file_folds.source_finite_join import HERE, compile_runtime, compile_variant, prove
from benchmarks.migration.api_migration import ROOT
from benchmarks.native.native_process import measured


def source_arms(root, kani, cbmc):
    runtime = compile_runtime(root)
    rows = {}
    for arm, tool, extension in (("cpp", cbmc, "cpp"), ("rust", kani, "rs")):
        text = (HERE / f"expanded_state_control.{extension}").read_text()
        for name, capped, checked in (("unbounded", False, 2), ("stale", True, 1), ("complete", True, 2)):
            folder = root / f"{arm}_{name}"
            folder.mkdir()
            source = folder / f"step.{extension}"
            update = text.replace("= false;", "= true;") if capped else text
            if checked == 1:
                control = "checked_counters = 2;" if arm == "cpp" else "CHECKED_COUNTERS: usize = 2;"
                assert update.count(control) == 1
                update = update.replace(control, control.replace("2", "1"))
            source.write_text(update, encoding="utf-8")
            digest = sha256(source.read_bytes()).hexdigest()
            proved, seconds = prove(tool, source, arm)
            assert proved == (name != "complete"), (arm, name, proved)
            image = compile_variant(arm, source, runtime, proved, initial=0, words=3)
            assert sha256(source.read_bytes()).hexdigest() == digest
            rows[folder.name] = dict(arm=arm, treatment=name, image=image, parallel=proved,
                                     proof_seconds=seconds, source_sha256=digest)
    return rows


def mizume_arms(binary, root):
    rows = {}
    for name, capped in (("unbounded", False), ("complete", True)):
        folder = root / f"mizume_{name}"
        folder.mkdir()
        graph = folder / "state.spg.json"
        seed(binary, graph, embedded=True, capped=capped)
        digest = sha256(graph.read_bytes()).hexdigest()
        result = ok(binary, graph, "deliver", dict(revision=1, output="csv_rows", edits=[], fold_parallel_lanes=4))
        profile = result["fold_parallel"]
        assert profile.get("finite_folds", 0) == int(not capped), result
        if capped:
            assert profile["skipped"] == {"counter_dependent_transition":1}, result
        assert sha256(graph.read_bytes()).hexdigest() == digest
        rows[folder.name] = dict(arm="mizume", treatment=name, image=folder / "csv_rows", parallel=not capped,
                                 profile=profile, source_sha256=digest)
    return rows


def run_study(binary, root, kani, cbmc):
    variants = source_arms(root, kani, cbmc) | mizume_arms(binary, root)
    start, finish = b'1,"', b'",end\r\n'
    long = start + b"\n" * (CAPACITY - len(start) - len(finish)) + finish
    cases = {"empty":b"", "small":start + b"\n" + finish, "partitioned":long,
             "across_reads":long + b'2,"a\nb",end\r\n'}
    incoming, outgoing = root / "input", root / "output"
    truth = {}
    for name, data in cases.items():
        incoming.write_bytes(data)
        prior = csv.field_size_limit(max(csv.field_size_limit(), len(data)))
        try:
            rows = list(csv.reader(StringIO(data.decode("ascii"), newline=""), strict=True))
        finally:
            csv.field_size_limit(prior)
        embedded = sum(field.count("\n") for row in rows for field in row)
        truth[name] = dict(rows=len(rows), open_quoted=0, exact_embedded=embedded, capped_embedded=min(embedded, EMBEDDED_LIMIT))
        for variant in variants.values():
            status, _ = measured([variant["image"], incoming, outgoing])
            seen = tuple(map(int, outgoing.read_text().splitlines()))
            assert status == 0 and seen[:2] == (len(rows), 0), (name, variant, status, seen)
            expected = embedded if variant["treatment"] == "unbounded" else min(embedded, EMBEDDED_LIMIT)
            matches = seen[2] == expected
            assert matches == (variant["treatment"] != "stale" or name in ("empty", "small")), (name, variant, seen)
            variant.setdefault("observations", {})[name] = dict(embedded=seen[2], matched=matches)
    for variant in variants.values():
        artifact = variant.pop("image")
        variant["artifact_sha256"] = sha256(artifact.read_bytes()).hexdigest()
    return dict(buffer_bytes=CAPACITY, cap=EMBEDDED_LIMIT, independent=truth, variants=variants)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--cbmc", required=True, type=Path)
    parser.add_argument("--kani", required=True, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-join-shape-") as directory:
        print(json.dumps(run_study(args.binary.resolve(), Path(directory).resolve(),
                                   args.kani.resolve(), args.cbmc.resolve()), indent=2))


if __name__ == "__main__":
    main()
