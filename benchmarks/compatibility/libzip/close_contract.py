"""Measure libzip's archive opening and commit behavior across four releases."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from signal import Signals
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
LIBZIPPP_ARCHIVES = {
    "6.1-1.9.2": "3796f174780f23938749da493cf4cbc4c55f84a568ec395f2c256dfe10129305",
    "7.0-1.10.1": "67d6808406b4fc255016ede52c7b5105e2d0e43899a3331de9ed86da5dea07a1",
    "7.1-1.10.1": "9ded3c4b5641e65d2b3a3dd0cbc4106209ee17c17df70e5187e7171420752546",
}
LIBZIPPP_LIBRARIES = {
    "1.9.2": "fd6a7f745de3d69cf5603edc9cb33d2890f0198e415255d0987a0cf10d824c6f",
    "1.10.1": ARCHIVES["1.10.1"],
}
LIBZIPPP_CASES = ("empty-default", "empty-keep", "stable", "rewrite-same-length",
                 "shrink-default", "shrink-unchecked", "cwd-relative", "cwd-absolute")
DISABLED = (
    "BUILD_SHARED_LIBS", "BUILD_TOOLS", "BUILD_REGRESS", "BUILD_EXAMPLES", "BUILD_DOC",
    "ENABLE_COMMONCRYPTO", "ENABLE_OPENSSL", "ENABLE_MBEDTLS", "ENABLE_GNUTLS",
    "ENABLE_WINDOWS_CRYPTO", "ENABLE_BZIP2", "ENABLE_LZMA", "ENABLE_ZSTD",
)


def build_library(root, version, archive):
    subprocess.run(["tar", "-xzf", archive, "-C", root], check=True)
    source = root / f"libzip-{version}"
    build = root / "build"
    configure = ["cmake", "-S", source, "-B", build, "-DCMAKE_BUILD_TYPE=Release"]
    configure.extend(f"-D{option}=OFF" for option in DISABLED)
    for command in (configure, ["cmake", "--build", build, "--target", "zip", "--parallel", "2"]):
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode != 0:
            raise RuntimeError(result.stdout)
    library, = build.rglob("libzip.a")
    return source / "lib", build, library


def build_probe(root, include, build, library):
    executable = root / "probe"
    subprocess.run(
        ["clang", "-std=c17", "-Wall", "-Werror", "-I", include, "-I", build,
         Path(__file__).with_suffix(".c"), library, "-lz", "-o", executable],
        check=True,
    )
    return executable


def observe(executable, root, case, *, record_signal=False):
    directory = root / case
    directory.mkdir()
    response = subprocess.run([executable, case], text=True, cwd=directory, timeout=5,
                              stdout=subprocess.PIPE)
    if not record_signal or response.returncode > 0:
        response.check_returncode()
    output = directory / "result.zip"
    members = None
    if output.is_file() and output.stat().st_size != 0:
        with ZipFile(output) as archive:
            if archive.testzip() is not None:
                raise ValueError(f"{case} produced a ZIP with a CRC mismatch")
            members = {name: archive.read(name).decode("ascii") for name in archive.namelist()}
    result = dict(case=case, reported=response.stdout.strip(), file_exists=output.exists(), members=members)
    if response.returncode < 0:
        result["signal"] = Signals(-response.returncode).name
    return result


def checked_archive(directory, filename, expected):
    archive = directory / filename
    if sha256(archive.read_bytes()).hexdigest() != expected:
        raise ValueError(f"unexpected SHA-256 for {archive.name}")
    return archive


def observe_libzip(directory):
    results = []
    for version, expected in ARCHIVES.items():
        archive = checked_archive(directory, f"libzip-{version}.tar.gz", expected)
        with TemporaryDirectory(prefix="mizume-libzip-") as work:
            root = Path(work)
            executable = build_probe(root, *build_library(root, version, archive))
            cases = [observe(executable, root, case) for case in CASES]
        results.append(dict(version=version, source_sha256=expected, cases=cases))
    return results


def observe_libzippp(directory):
    results = []
    with TemporaryDirectory(prefix="mizume-libzippp-") as work:
        root = Path(work)
        for libzip, library_hash in LIBZIPPP_LIBRARIES.items():
            lib_root = root / libzip
            lib_root.mkdir()
            archive = checked_archive(directory, f"libzip-{libzip}.tar.gz", library_hash)
            include, build, library = build_library(lib_root, libzip, archive)
            for wrapper, wrapper_hash in LIBZIPPP_ARCHIVES.items():
                run = lib_root / wrapper
                run.mkdir()
                archive = checked_archive(directory, f"libzippp-v{wrapper}.tar.gz", wrapper_hash)
                subprocess.run(["tar", "-xzf", archive, "--strip-components", "1", "-C", run], check=True)
                source = run / "src"
                executable = run / "probe"
                subprocess.run(
                    ["clang++", "-std=c++17", "-I", include, "-I", build, "-I", source,
                     Path(__file__).with_suffix(".cpp"), source / "libzippp.cpp",
                     library, "-lz", "-o", executable],
                    check=True,
                )
                cases = [observe(executable, run, case, record_signal=True) for case in LIBZIPPP_CASES]
                results.append(dict(libzip=libzip, libzip_sha256=library_hash,
                                    libzippp=wrapper, libzippp_sha256=wrapper_hash, cases=cases))
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive_directory", type=Path, help="Directory holding the source tarballs")
    parser.add_argument("--libzippp", action="store_true", help="Measure C++ wrapper releases against two libzip releases")
    args = parser.parse_args()
    measure = observe_libzippp if args.libzippp else observe_libzip
    results = measure(args.archive_directory.resolve())
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
