"""Replay an upstream stb_image declaration and exported-name mismatch."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import platform
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name


GLOBAL = (
    "stbi_set_flip_vertically_on_load",
    "stbi_set_unpremultiply_on_load",
    "stbi_convert_iphone_png_to_rgb",
)
LOCAL = tuple(f"{symbol}_thread" for symbol in GLOBAL)
REVISIONS = (
    ("before_thread_options", "7cce4c3ad9a147c67258c5966f676d8436140939", GLOBAL, None),
    ("first_thread_option", "eb48fbdcede98f93dab3a5e42ce5b0072b739cf1", (*GLOBAL, LOCAL[0]), None),
    ("two_more_thread_options", "2c8cd33e2eb331f94c27c0cbe79694216f434339",
     (*GLOBAL, *LOCAL), LOCAL[1]),
    ("fixed", "4d160de463003e8e35660eeb1ed4891419dddbdb", (*GLOBAL, *LOCAL), None),
)


def command(args, directory, passed=None):
    result = run(args, cwd=directory, check=False, capture_output=True, timeout=40)
    if passed is not None and (result.returncode == 0) != passed:
        raise ValueError(args, result.stdout.decode(), result.stderr.decode())
    return result


def owner_link(binary, header, library, symbols, root, missing):
    result = command([binary, "check-header-link", header, library, *symbols], root, passed=not missing)
    report = json.loads(result.stdout)
    if missing:
        [issue] = report["diagnostics"]
        if issue["code"] != "c_header_link_failed" or missing not in issue["message"]:
            raise ValueError(report)
        return dict(status="rejected", failed_symbol=missing)
    if report["linked_symbols"] != list(symbols) or report["library_sha256"] != sha256(library.read_bytes()).hexdigest():
        raise ValueError(report)
    return dict(status="accepted", linked_symbols=report["linked_symbols"])


def conventional_links(root, library, symbols, missing):
    statements = "\n".join(f"    {name}(0);" for name in symbols)
    c_client = root / "client.c"
    c_client.write_text(f'#include "stb_image.h"\nint main(void) {{\n{statements}\n    return 0;\n}}\n')
    rust_client = root / "client.rs"
    declarations = "\n".join(f"    fn {name}(flag: core::ffi::c_int);" for name in symbols)
    rust_client.write_text(f'unsafe extern "C" {{\n{declarations}\n}}\n'
                           f"fn main() {{ unsafe {{\n{statements}\n}} }}\n")
    arms = {
        "c": ["clang", "-std=c17", c_client, library],
        "cpp": ["clang++", "-std=c++17", "-x", "c++", c_client, "-x", "none", library],
        "rust": ["rustc", "--edition", "2024", rust_client, "-C", f"link-arg={library}"],
    }
    rows = {}
    for name, args in arms.items():
        result = command([*args, "-o", root / f"client-{name}"], root, passed=not missing)
        if missing and missing not in result.stderr.decode():
            raise ValueError(result.stderr.decode())
        rows[name] = "rejected" if missing else "accepted"
    return rows


def build(root, repository, revision, options=()):
    root.mkdir()
    header = root / "stb_image.h"
    header.write_bytes(command(["git", "show", f"{revision}:stb_image.h"], repository, passed=True).stdout)
    source = root / "implementation.c"
    source.write_text('#define STB_IMAGE_IMPLEMENTATION\n#include "stb_image.h"\n')
    base = ["clang", "-std=c17", "-DSTBI_ONLY_PNG", *options]
    library = root / library_name("stb-png")
    command([*base, "-O2", *SHARED_COMPILER_OPTIONS, source, "-lm", "-o", library], root, passed=True)
    lint = command([*base, "-Werror=missing-prototypes", "-fsyntax-only", source], root)
    errors = [line.rsplit(" error: ", 1)[-1] for line in lint.stderr.decode().splitlines()
              if " error: " in line]
    return header, library, dict(status=lint.returncode, errors=errors)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="the upstream stb Git repository")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    repo, binary = args.repository.resolve(), args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-stb-abi-") as directory:
        root = Path(directory).resolve()
        rows = []
        for name, revision, symbols, missing in REVISIONS:
            work = root / name
            header, library, lint = build(work, repo, revision)
            rows.append(dict(stage=name, revision=revision, header_sha256=sha256(header.read_bytes()).hexdigest(),
                             library_sha256=sha256(library.read_bytes()).hexdigest(),
                             ordinary_build="accepted", syntax_lint=lint,
                             mizume=owner_link(binary, header, library, symbols, work, missing),
                             source_consumers=conventional_links(work, library, symbols, missing)))
        if not any("stbi__unpremultiply_on_load_thread" in error for error in rows[2]["syntax_lint"]["errors"]):
            raise ValueError("Clang should identify the mismatched public implementation name")
        work = root / "fixed-no-tls"
        header, library, lint = build(work, repo, REVISIONS[-1][1], ("-DSTBI_NO_THREAD_LOCALS",))
        rows.append(dict(stage="fixed_no_tls", revision=REVISIONS[-1][1], syntax_lint=lint,
                         selected=owner_link(binary, header, library, GLOBAL, work, None),
                         source_consumers=conventional_links(work, library, GLOBAL, None),
                         requiring_tls=owner_link(binary, header, library, LOCAL[:1], work, LOCAL[0])))
    print(json.dumps(dict(host=platform.platform(), cases=rows), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
