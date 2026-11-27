"""Recompute paired input, cached input, and output differences for API experiments."""

from argparse import ArgumentParser
import gzip
import json
from pathlib import Path
from statistics import median

from benchmarks.agents.compare import ROOT


WEIGHTS = (0, 0.1, 0.5, 1)
EDIT_REPORTS = {
    "sqlite_new_tool": "sqlite-api-alias-production.jsonl",
    "sqlite_verified_receipt": "sqlite-alias-verified-scope.jsonl",
    "fmt_compound": "fmt-api-cases-codex.jsonl",
}


def compare(rows, keys, baseline, candidate):
    indexed = {}
    for row in rows:
        pair = tuple(row[key] for key in keys)
        key = pair, row["mode"]
        if key in indexed or row["mode"] not in (baseline, candidate):
            raise ValueError(f"invalid paired row: {key}")
        if not row["accepted"] or not 0 <= row["cached_input_tokens"] <= row["input_tokens"]:
            raise ValueError(f"cannot derive input statistics: {key}")
        indexed[key] = row
    differences = []
    for (pair, mode), old in indexed.items():
        if mode != baseline:
            continue
        new = indexed[pair, candidate]
        total = new["input_tokens"] - old["input_tokens"]
        cached = new["cached_input_tokens"] - old["cached_input_tokens"]
        differences.append((total - cached, cached, new["output_tokens"] - old["output_tokens"]))
    if not differences or len(indexed) != 2 * len(differences):
        raise ValueError("each fixture and repetition needs both treatments")
    return dict(pairs=len(differences),
                uncached_delta=median(uncached for uncached, _, _ in differences),
                cached_delta=median(cached for _, cached, _ in differences),
                output_delta=median(output for _, _, output in differences),
                weighted_input_delta={weight: median(uncached + weight * cached for uncached, cached, _ in differences)
                                      for weight in WEIGHTS})


def measure(directory):
    report = {}
    models = set()
    for experiment, name in EDIT_REPORTS.items():
        header, *rows = map(json.loads, (directory / name).read_text().splitlines())
        models.add(header["model"])
        report[experiment] = {
            cohort: compare([r for r in rows if cohort == "all" or
                             (r["expected"] == "APPLIED") == (cohort == "edit")],
                            ("repetition", "task"), "baseline", "alias")
            for cohort in ("edit", "hold", "all")
        }
    with gzip.open(directory / "api-case-scope-codex.jsonl.gz", "rt") as reader:
        header, *rows = map(json.loads, reader)
        models.add(header["model"])
    report["full_scope"] = {
        size: compare([r for r in rows if r["candidates"] == size],
                      ("repetition", "state"), "paged", "decision")
        for size in (60, 200)
    }
    model, = models
    return dict(model=model, results=report)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, default=ROOT / "docs/measurements")
    args = parser.parse_args()
    print(json.dumps(measure(args.records), indent=2))


if __name__ == "__main__":
    main()
