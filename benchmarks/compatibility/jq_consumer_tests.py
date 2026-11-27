"""Replay the jq.py tests that blocked Debian's jq 1.8.0 migration."""

from argparse import ArgumentParser
from hashlib import sha256
from importlib.metadata import version as package_version
import json
import os
from pathlib import Path
import platform
from subprocess import PIPE, STDOUT, run
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree


BINDINGS = {
    "old": "ea25479eeb0e4f00fb18cb88caf606bbb8a65eceaf200fbbc979355ffeac0a81",
    "updated": "ae3054c50ce2f65767f5a3817977d8c05a7a6facaf3523d5fda241512db22d8b",
}
VERSIONS = {
    "1.7.1": ("old", "478c9ca129fd2e3443fe27314b455e211e0d8c60bc8ff7df703873deeee580c2"),
    "1.8.0": ("updated", "91811577f91d9a6195ff50c2bffec9b72c8429dc05ec3ea022fd95c06d2b319c"),
}
FAILED_TESTS = [
    "tests.jq_old_tests.test_value_error_is_raised_if_program_is_invalid",
    "tests.jq_tests.test_value_error_is_raised_if_program_is_invalid",
]


def command(args, cwd, *, env=None, exits=(0,)):
    result = run(args, cwd=cwd, env=env, encoding="utf-8", stdout=PIPE, stderr=STDOUT, timeout=180)
    if result.returncode not in exits:
        raise RuntimeError(f"{args}: {result.returncode}\n{result.stdout}")
    return result


def extract(archive, checksum, target):
    if sha256(archive.read_bytes()).hexdigest() != checksum:
        raise ValueError(f"unexpected archive contents: {archive}")
    target.mkdir()
    command(["tar", "-xzf", archive, "--strip-components=1", "-C", target], target)


def build_jq(root, version, archive, checksum):
    install = root / f"jq-{version}"
    source = root / f"jq-{version}-source"
    extract(archive, checksum, source)
    command(["./configure", f"--prefix={install}", "--with-oniguruma=builtin",
             "--disable-maintainer-mode", "--disable-shared", "--enable-static", "CFLAGS=-O2 -fPIC"], source)
    command(["make", "-j3"], source)
    command(["make", "install"], source)
    if command([install / "bin/jq", "--version"], root).stdout.strip() != f"jq-{version}":
        raise ValueError(f"unexpected jq version: {version}")
    return install


def replay(root, version, install, label, archive):
    source = root / f"jqpy-{label}-{version}"
    extract(archive, BINDINGS[label], source)
    env = {
        **os.environ,
        "JQPY_USE_SYSTEM_LIBS": "1",
        "CPPFLAGS": f"-I{install / 'include'}",
        "LDFLAGS": f"-L{install / 'lib'}",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    command([sys.executable, "setup.py", "build_ext", "--inplace"], source, env=env)
    report = source / "test-results.xml"
    result = command([sys.executable, "-m", "pytest", "-q", f"--junitxml={report}", "tests"],
                     source, env=env, exits=(0, 1))
    cases = ElementTree.parse(report).findall(".//testcase")
    failures = [case for case in cases if case.find("failure") is not None]
    failed = sorted(f"{case.attrib['classname']}.{case.attrib['name']}" for case in failures)
    expected_failures = FAILED_TESTS if (label, version) == ("old", "1.8.0") else []
    assert len(cases) == 66 and failed == expected_failures, result.stdout
    assert all(case.find("error") is None and case.find("skipped") is None for case in cases), result.stdout
    assert result.returncode == bool(failed), result.stdout
    probe = command([sys.executable, "-c", """
import jq
import json
from pathlib import Path

assert Path(jq.__file__).resolve().parent == Path.cwd()
results = {}
for name in ("compile", "jq"):
    try:
        getattr(jq, name)("!")
    except ValueError as error:
        results[name] = {"exception": type(error).__name__, "message": str(error)}
    else:
        raise AssertionError("invalid input compiled")
print(json.dumps(results))
"""], source, env=env)
    return dict(passed=len(cases) - len(failed), failed=failed), json.loads(probe.stdout)


def study(root, inputs):
    archives = {label: inputs / f"jqpy-{label}.tar.gz" for label in BINDINGS}
    results = {}
    for version, (label, checksum) in VERSIONS.items():
        checkout = root / f"jqpy-{label}"
        extract(archives[label], BINDINGS[label], checkout)
        install = build_jq(root, version, checkout / "deps" / f"jq-{version}.tar.gz", checksum)
        old, old_diagnostics = replay(root, version, install, "old", archives["old"])
        updated, updated_diagnostics = replay(root, version, install, "updated", archives["updated"])
        assert old_diagnostics == updated_diagnostics
        assert old_diagnostics["compile"] == old_diagnostics["jq"]
        results[version] = dict(old=old, updated=updated, diagnostic=old_diagnostics["compile"])
    assert results["1.7.1"]["diagnostic"] != results["1.8.0"]["diagnostic"]
    return dict(system=platform.system(), arch=platform.machine(), python=platform.python_version(),
                tools={name: package_version(name) for name in ("Cython", "pytest", "setuptools")},
                results=results)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-jq-consumer-") as work:
        report = study(Path(work).resolve(), args.inputs.resolve())
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
