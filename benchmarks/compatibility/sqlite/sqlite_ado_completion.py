"""Replay the Microsoft.Data.Sqlite RETURNING regression across published versions."""

from argparse import ArgumentParser
from contextlib import closing
import itertools
import json
import os
from pathlib import Path
from shutil import copytree
import sqlite3
from tempfile import TemporaryDirectory

from benchmarks.compatibility.sqlite import sqlite_finalize
from benchmarks.compatibility.sqlite.sqlite_wrapper_comparison import SQLITE_RELEASE, SQLITE_VERSION
from benchmarks.compatibility.zlib.zlib_count_contract import command


SOURCES = Path(__file__).resolve().with_name("ado")
VERSIONS = ("7.0.9", "7.0.10")
METHODS = ("scalar", "non_query", "reader", "reader_to_completion", "scalar_with_transaction")
EXPLICIT_COMPLETION = {"reader_to_completion", "scalar_with_transaction"}
FAILURE_PHASES = {"reader": "dispose", "reader_to_completion": "read", "scalar_with_transaction": "commit"}


def build(root, source, dotnet, env):
    project = root / "project"
    copytree(SOURCES, project)
    assemblies = {}
    for version in VERSIONS:
        version_property = f"-p:WrapperVersion={version}"
        output = root / version
        command([dotnet, "restore", "Probe.csproj", version_property, "--locked-mode", "--source", source],
                project, env=env)
        command([dotnet, "build", "Probe.csproj", version_property, "--no-restore", "-c", "Release",
                 "-p:UseSharedCompilation=false", "-nodeReuse:false", "-o", output], project, env=env)
        assemblies[version] = output / "Probe.dll"
    return assemblies


def observe(root, dotnet, assembly, version, engine, env):
    fixed = version == VERSIONS[1]
    cases = {}
    for method, lock in itertools.product(METHODS, ("unlocked", "locked")):
        label = f"{method}_{lock}"
        path = root / f"{version}-{label}.sqlite"
        row = json.loads(command([dotnet, assembly, engine, method, lock, path], root, env=env))
        assert row.pop("version") == version and row.pop("sqliteVersion") == SQLITE_VERSION, row
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            row["persisted_rows"] = [id_ for id_, in db.execute("SELECT id FROM jobs ORDER BY id")]
        locked = lock == "locked"
        reports_busy = locked and (fixed or method in EXPLICIT_COMPLETION)
        success_value = (1 if fixed else -1) if method == "non_query" else 2
        expected = dict(status=sqlite3.SQLITE_BUSY if reports_busy else sqlite3.SQLITE_OK,
                        value=None if reports_busy else success_value, persisted_rows=[1] if locked else [1, 2],
                        failed_at=FAILURE_PHASES.get(method, "execute") if reports_busy else None)
        assert row == expected, (version, label, row, expected)
        cases[label] = row
    return cases


def run(root, dotnet, archives, source):
    assets = root / "archives"
    assets.mkdir()
    _, engine = sqlite_finalize.build(archives, root / "sqlite", assets, SQLITE_VERSION,
                                      release=SQLITE_RELEASE, threadsafe=1)
    env = {**os.environ, "DOTNET_CLI_HOME": str(root / "dotnet-home"),
           "NUGET_PACKAGES": str(root / "nuget-packages"), "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
           "DOTNET_GENERATE_ASPNET_CERTIFICATE": "false", "DOTNET_NOLOGO": "1"}
    assemblies = build(root, source, dotnet, env)
    versions = {version: observe(root, dotnet, binary, version, engine, env) for version, binary in assemblies.items()}
    return dict(sdk=command([dotnet, "--version"], root, env=env).decode().strip(), sqlite_version=SQLITE_VERSION,
                wrappers=versions)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--dotnet", default="dotnet")
    parser.add_argument("--source", default="https://api.nuget.org/v3/index.json",
                        help="NuGet package source URL or local package directory")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-ado-") as tmp:
        source = args.source if "://" in args.source else str(Path(args.source).resolve())
        result = run(Path(tmp).resolve(), args.dotnet, args.archives.resolve(), source)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
