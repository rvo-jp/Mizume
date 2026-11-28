"""Measure libzip's archive opening and commit behavior across four releases."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile


ARCHIVES = {
    "1.5.2": "be694a4abb2ffe5ec02074146757c8b56084dbcebf329123c84b205417435e15",
    "1.6.0": "70c4bb351dec256fb727053a161faa14c6fe244988b12943800aafc5ccbf5aff",
    "1.10.0": "52a60b46182587e083b71e2b82fcaaba64dd5eb01c5b1f1bc71069a3858e40fe",
    "1.10.1": "9669ae5dfe3ac5b3897536dc8466a874c8cf2c0e3b1fdd08d75b273884299363",
}
CASES = ("open-existing-zero", "empty-default", "empty-keep", "shrink-checked", "shrink-unchecked")
DISABLED = (
    "BUILD_SHARED_LIBS", "BUILD_TOOLS", "BUILD_REGRESS", "BUILD_EXAMPLES", "BUILD_DOC",
    "ENABLE_COMMONCRYPTO", "ENABLE_OPENSSL", "ENABLE_MBEDTLS", "ENABLE_GNUTLS",
    "ENABLE_WINDOWS_CRYPTO", "ENABLE_BZIP2", "ENABLE_LZMA", "ENABLE_ZSTD",
)


def build_probe(root, version, archive):
    subprocess.run(["tar", "-xzf", archive, "-C", root], check=True)
    source = root / f"libzip-{version}"
    build = root / "build"
    executable = root / "probe"
    configure = ["cmake", "-S", source, "-B", build, "-DCMAKE_BUILD_TYPE=Release"]
    configure.extend(f"-D{option}=OFF" for option in DISABLED)
    for command in (configure, ["cmake", "--build", build, "--target", "zip", "--parallel", "2"]):
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode != 0:
            raise RuntimeError(result.stdout)
    library, = build.rglob("libzip.a")
    subprocess.run(
        ["clang", "-std=c17", "-Wall", "-Werror", "-I", source / "lib", "-I", build,
         Path(__file__).with_suffix(".c"), library, "-lz", "-o", executable],
        check=True,
    )
    return executable


def observe(executable, root, case):
    directory = root / case
    directory.mkdir()
    response = subprocess.check_output([executable, case], text=True, cwd=directory, timeout=5).strip()
    output = directory / "result.zip"
    members = None
    if output.is_file() and output.stat().st_size != 0:
        with ZipFile(output) as archive:
            if archive.testzip() is not None:
                raise ValueError(f"{case} produced a ZIP with a CRC mismatch")
            members = {name: archive.read(name).decode("ascii") for name in archive.namelist()}
    return dict(case=case, reported=response, file_exists=output.exists(), members=members)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive_directory", type=Path, help="Directory holding the four libzip source tarballs")
    args = parser.parse_args()
    results = []
    for version, expected in ARCHIVES.items():
        archive = args.archive_directory.resolve() / f"libzip-{version}.tar.gz"
        actual = sha256(archive.read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"unexpected SHA-256 for {archive.name}")
        with TemporaryDirectory(prefix="mizume-libzip-") as work:
            root = Path(work)
            executable = build_probe(root, version, archive)
            cases = [observe(executable, root, case) for case in CASES]
        results.append(dict(version=version, source_sha256=actual, cases=cases))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
