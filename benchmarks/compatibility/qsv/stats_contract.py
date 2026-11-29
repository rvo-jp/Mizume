"""Compare qsv's column statistics across CSV, cached JSONL, and downstream commands."""

from argparse import ArgumentParser
from csv import DictReader
from hashlib import file_digest
import json
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory


QSV_VERSIONS = ("21.1.0", "22.0.1", "25.0.0")
DUCKDB_VERSION = "1.4.3"
CSV = "recorded_date,,value,weight\n1970-01-01,5,10,1\n2020-06-15,7,20,3\n"
STATS = ("stats", "--force", "--stats-jsonl", "-c", "1", "--infer-dates", "--cardinality")
CACHE = "data.stats.csv.data.jsonl"
DENOMINATORS = {
    "regular": "a,b\n1,x\n,y\n",
    "trailing_blank": "a,b\n1,x\n,y\n\n",
    "interior_blank": "a,b\n1,x\n\n,y\n",
    "quoted_blank": 'a,b\n1,"x\n\ny"\n,y\n',
}
RATIO_FIELDS = ("nullcount", "sparsity", "cardinality", "uniqueness_ratio")


def invoke(binary, cwd, *args, check=True):
    return subprocess.run([binary, *args], cwd=cwd, check=check, capture_output=True,
                          text=True, timeout=15)


def consumer(binary, folder, *command):
    response = invoke(binary, folder, *command, "data.csv", check=False)
    if response.returncode == 0:
        return dict(exit=0), response.stdout
    return dict(exit=response.returncode, missing_field="missing field `field`" in response.stderr), ""


def qsv_case(binary, folder):
    (folder / "data.csv").write_text(CSV)
    stats = invoke(binary, folder, *STATS, "data.csv")
    csv_date = next(row for row in DictReader(stats.stdout.splitlines()) if row["field"] == "recorded_date")
    stored = [json.loads(line) for line in (folder / CACHE).read_text().splitlines()]
    cache_date = next(row for row in stored if row.get("field") == "recorded_date")
    unnamed = next(row for row in stored if row.get("field", "") == "")
    conversion, lines = consumer(binary, folder, "tojsonl")
    if lines:
        conversion["rows"] = [json.loads(line) for line in lines.splitlines()]
    schema, body = consumer(binary, folder, "schema", "--stdout")
    if body:
        schema["empty_name_type"] = json.loads(body)["properties"][""]["type"]

    weighted = invoke(binary, folder, "stats", "-c", "0", "--median", "--weight", "weight", "data.csv")
    value = next(row for row in DictReader(weighted.stdout.splitlines()) if row["field"] == "value")
    approx = invoke(binary, folder, "stats", "-c", "0", "--median", "--quantile-method", "approx",
                    "--weight", "weight", "data.csv", check=False)
    return dict(
        csv_date={key: csv_date[key] for key in ("min", "max", "range", "mean")},
        cache_date={key: cache_date.get(key) for key in ("min", "max", "range", "mean")},
        cached_empty_name="field" in unnamed,
        tojsonl=conversion,
        schema=schema,
        weighted=dict(mean=value["mean"], median=value["median"], approx_exit=approx.returncode,
                      approx_reported_unsupported="does not yet support weighted" in approx.stderr),
    )


def legacy_cache(old, new, folder):
    (folder / "data.csv").write_text(CSV)
    invoke(old, folder, *STATS, "data.csv")
    cache = folder / CACHE
    original = cache.read_bytes()
    outcome, lines = consumer(new, folder, "tojsonl")
    rows = [json.loads(line) for line in lines.splitlines()]
    unchanged = original == cache.read_bytes()

    # Change one JSONL field to observe whether the consumer reads the existing cache.
    records = [json.loads(line) for line in original.splitlines()]
    value = next(row for row in records if row.get("field") == "value")
    value["type"] = "String"
    cache.write_text("".join(json.dumps(row) + "\n" for row in records))
    changed, lines = consumer(new, folder, "tojsonl")
    return dict(
        exit=outcome["exit"], cache_bytes_unchanged=unchanged,
        empty_name_values=[row[""] for row in rows],
        original_values=[row["value"] for row in rows],
        changed_cache_exit=changed["exit"],
        changed_cache_values=[json.loads(line)["value"] for line in lines.splitlines()],
    )


def duckdb_case(binary, folder):
    (folder / "data.csv").write_text(CSV)
    source = """
    CREATE TEMP VIEW source AS SELECT *
    FROM read_csv('data.csv', auto_detect=false, header=true,
                  columns={'recorded_date':'DATE','unnamed':'BIGINT','value':'BIGINT','weight':'BIGINT'});
    """
    stats_query = """
    SELECT min(recorded_date) AS min_date, max(recorded_date) AS max_date,
           CAST(make_timestamp_ms(avg(epoch_ms(recorded_date))::BIGINT) AS DATE) AS mean_date,
           sum(unnamed) AS empty_header_sum, weighted_avg(value, weight) AS value_weighted_mean
      FROM source;
    """
    rows_query = """
    SELECT json_object('recorded_date', recorded_date, '', unnamed, 'value', value, 'weight', weight) AS row
      FROM source ORDER BY recorded_date;
    """
    stats, = json.loads(invoke(binary, folder, "-no-stdin", "-json", "-c", source + stats_query).stdout)
    rows = json.loads(invoke(binary, folder, "-no-stdin", "-json", "-c", source + rows_query).stdout)
    return dict(stats=stats, rows=[row["row"] for row in rows])


def denominator_cases(qsv, duckdb, root):
    observed = {version: {} for version in qsv}
    controls = {}
    correct = dict(count=2, nullcount=1, sparsity=0.5, cardinality=2, uniqueness_ratio=1)
    inflated = correct | dict(count=3, sparsity=0.3333, uniqueness_ratio=0.6667)
    for name, data in DENOMINATORS.items():
        for version, binary in qsv.items():
            versions = observed[version][name] = {}
            for indexed in (False, True):
                key = "indexed" if indexed else "unindexed"
                folder = root / name / version / key
                folder.mkdir(parents=True)
                (folder / "source.csv").write_text(data)
                if indexed:
                    invoke(binary, folder, "index", "source.csv")
                count = int(invoke(binary, folder, "count", "source.csv").stdout)
                records = invoke(binary, folder, "stats", "--cardinality", "source.csv").stdout
                column = next(row for row in DictReader(records.splitlines()) if row["field"] == "a")
                result = dict(count=count, **{key: float(column[key]) for key in RATIO_FIELDS})
                expect_inflation = not indexed and version != "25.0.0" and name in ("trailing_blank", "interior_blank")
                assert result == (inflated if expect_inflation else correct), (name, version, indexed, result)
                versions[key] = result
        folder = root / name / "control"
        folder.mkdir()
        (folder / "source.csv").write_text(data)
        query = """
        WITH totals AS (
            SELECT count(*) AS row_count,
                   count(*)-count(a) AS nullcount,
                   count(DISTINCT a)+CAST(count(*)>count(a) AS INTEGER) AS cardinality
              FROM read_csv('source.csv', auto_detect=false, header=true,
                            columns={'a':'VARCHAR','b':'VARCHAR'})
        )
        SELECT row_count AS count, nullcount, cardinality,
               nullcount/row_count AS sparsity, cardinality/row_count AS uniqueness_ratio
          FROM totals;
        """
        actual, = json.loads(invoke(duckdb, folder, "-no-stdin", "-json", "-c", query).stdout)
        assert actual == correct, (name, actual)
        controls[name] = actual
    return dict(inputs=DENOMINATORS, qsv=observed, duckdb=controls)


def metadata(binary, expected):
    description = invoke(binary, binary.parent, "--version").stdout.splitlines()[0]
    version = description.split()[1].split("-")[0] if description.startswith("qsv ") else description.split()[0]
    if version != expected:
        raise ValueError(f"unexpected version for {binary}: {description}")
    with binary.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary_directory", type=Path)
    args = parser.parse_args()
    binaries = args.binary_directory.resolve()
    qsv = {version: binaries / f"qsv-{version}" for version in QSV_VERSIONS}
    duckdb = binaries / f"duckdb-v{DUCKDB_VERSION}"
    observations = {}
    for version, binary in qsv.items():
        digest = metadata(binary, version)
        with TemporaryDirectory(prefix="mizume-stats-") as directory:
            observations[version] = dict(binary_sha256=digest, **qsv_case(binary, Path(directory)))
    with TemporaryDirectory(prefix="mizume-stats-upgrade-") as directory:
        upgrade = legacy_cache(qsv["22.0.1"], qsv["25.0.0"], Path(directory))
    digest = metadata(duckdb, f"v{DUCKDB_VERSION}")
    with TemporaryDirectory(prefix="mizume-stats-sql-") as directory:
        control = dict(version=DUCKDB_VERSION, binary_sha256=digest, **duckdb_case(duckdb, Path(directory)))
    with TemporaryDirectory(prefix="mizume-stats-count-") as directory:
        denominators = denominator_cases(qsv, duckdb, Path(directory))
    print(json.dumps(dict(platform=f"{platform.system()} {platform.machine()}",
                          qsv=observations, legacy_cache=upgrade, duckdb=control,
                          denominators=denominators), indent=2))


if __name__ == "__main__":
    main()
