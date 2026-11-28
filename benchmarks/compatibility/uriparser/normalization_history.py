"""Observe pinned uriparser changes through the unmodified libkml URI wrapper."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

URIPARSER = {
    "0.9.8": "bfe94f6e54d0abb5afa7bb0411940b7242cb835a",
    "host_case": "e4774a2bf69c01c3b371f6a5d5f0c0c23577c38d",
    "port": "c8778b23ee0193df887ace7abf8a5d608b2804fd",
    "relative_path": "08df3b20b23f0ba9b94a7d31e8b7037065eeaf2e",
    "1.0.0": "04d8b8df5e0c6bf6c06e472540c015943a613bd2",
}
LIBKML = "916a801ed3143ab82c07ec108bad271aa441da16"
BOOST = {
    "smart_ptr": "1650077eee2c62d05d9deeff06a75c058648101a",
    "config": "2bd6f0dfc52ff1fb1bd502361f4d0c750ce51d93",
    "assert": "242fdfb1373127331cb229379b50b1dba0f53e49",
    "core": "622476533c60b979d0b6a406d601c88219092cdb",
}
CASES = {
    "existing_libkml_test": "this/../a/relative/url.kmz/../file.kml#id",
    "existing_engine_test": "this/../is/a/relative/../uri.x",
    "stable_absolute": "http://example.org:80/doc.kml",
    "host_octets": "http://%c3%a9.example/doc.kml",
    "port_leading_zeros": "http://example.org:00080/doc.kml",
    "relative_segment": ".//folder/doc.kml",
    "absolute_segment": "/.//folder/doc.kml",
    "combined": "http://%c3%a9.example:00080/doc.kml",
}
DRIVER = r"""
#include "kml/base/uri_parser.h"
#include "kml/engine/kml_uri.h"

#include <iostream>
#include <string>

static bool record(const char* phase, const kmlbase::UriParser& uri) {
    std::string text;
    std::string host;
    std::string port;
    if (!uri.ToString(&text)) return false;
    bool has_host = uri.GetHost(&host);
    bool has_port = uri.GetPort(&port);
    const auto emit = [](const std::string& value) {
        std::cout << value.size() << ':' << value;
    };
    emit(phase);
    emit(text);
    emit(has_host ? "1" : "0");
    emit(host);
    emit(has_port ? "1" : "0");
    emit(port);
    std::cout << '\n';
    return true;
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    kmlbase::UriParser uri;
    if (!uri.Parse(argv[1]) || !record("raw", uri)) return 3;
    if (!uri.Normalize() || !record("normalized", uri)) return 4;
    std::string text;
    if (!uri.ToString(&text)) return 5;
    kmlbase::UriParser reparsed;
    if (!reparsed.Parse(text.c_str()) || !record("reparsed", reparsed)) return 6;
    std::string engine_text;
    if (!kmlengine::NormalizeUri(argv[1], &engine_text) || engine_text != text) return 7;
}
"""


def command(*args, cwd=None, data=None):
    return subprocess.run(
        args, cwd=cwd, input=data, stdout=subprocess.PIPE, check=True, timeout=180
    ).stdout


def archive(repo, revision, destination):
    destination.mkdir()
    packed = command("git", "archive", revision, cwd=repo)
    command("tar", "-xf", "-", "-C", destination, data=packed)


def observe(text):
    observed = {}
    for row in text.splitlines():
        values = []
        for _ in range(6):
            prefix, row = row.split(b":", 1)
            size = int(prefix)
            values.append(row[:size].decode("ascii"))
            row = row[size:]
        assert not row, row
        phase, uri, has_host, host, has_port, port = values
        observed[phase] = dict(
            uri=uri, host=host if has_host == "1" else None,
            port=port if has_port == "1" else None,
        )
    assert tuple(observed) == ("raw", "normalized", "reparsed"), observed
    return observed


def observe_versions(workspace, uri_checkout, kml_checkout, boost_checkout):
    clang = shutil.which("clang")
    clangxx = shutil.which("clang++")
    if clang is None or clangxx is None:
        raise ValueError("Clang and Clang++ are required")
    kml = workspace / "libkml"
    archive(kml_checkout, LIBKML, kml)
    includes = []
    for name, revision in BOOST.items():
        module = workspace / name
        archive(boost_checkout / name, revision, module)
        includes.extend(("-I", module / "include"))
    driver = workspace / "driver.cc"
    driver.write_text(DRIVER)
    observations = {}
    masks = {}
    for name, revision in URIPARSER.items():
        upstream = workspace / name
        archive(uri_checkout, revision, upstream)
        build = upstream / "build"
        command(
            "cmake", "-S", upstream, "-B", build,
            f"-DCMAKE_C_COMPILER={clang}", "-DCMAKE_BUILD_TYPE=Release",
            "-DURIPARSER_BUILD_DOCS=OFF", "-DURIPARSER_BUILD_TESTS=OFF",
            "-DURIPARSER_BUILD_TOOLS=OFF", "-DURIPARSER_BUILD_WCHAR_T=OFF",
            "-DURIPARSER_SHARED_LIBS=OFF", "-DBUILD_SHARED_LIBS=OFF",
        )
        command("cmake", "--build", build, "--parallel", "4")
        library, = build.rglob("liburiparser.a")
        observations[name] = observe_wrapper(
            clangxx, upstream, build, kml, includes, driver, library,
            kml / "src/kml/base/uri_parser.cc", CASES,
        )
        if name == "1.0.0":
            masks = observe_masks(clangxx, upstream, build, kml, includes, driver, library)
    return {
        "sources": {"uriparser": URIPARSER, "libkml": LIBKML, "boost": BOOST},
        "clang": command(clang, "--version").decode().splitlines()[0],
        "inputs": CASES,
        "observations": observations,
        "normalization_masks_on_1_0_0": masks,
    }


def observe_masks(clangxx, upstream, build, kml, includes, driver, library):
    source = kml / "src/kml/base/uri_parser.cc"
    compare = {
        "literal_port": (
            "URI_NORMALIZE_SCHEME | URI_NORMALIZE_USER_INFO | URI_NORMALIZE_HOST | "
            "URI_NORMALIZE_PATH | URI_NORMALIZE_QUERY | URI_NORMALIZE_FRAGMENT",
            ("port_leading_zeros", "host_octets", "combined"),
        ),
        "literal_host_and_port": (
            "URI_NORMALIZE_SCHEME | URI_NORMALIZE_USER_INFO | URI_NORMALIZE_PATH | "
            "URI_NORMALIZE_QUERY | URI_NORMALIZE_FRAGMENT",
            ("host_octets", "port_leading_zeros", "combined", "existing_libkml_test"),
        ),
        "literal_path": (
            "URI_NORMALIZE_SCHEME | URI_NORMALIZE_USER_INFO | URI_NORMALIZE_HOST | "
            "URI_NORMALIZE_QUERY | URI_NORMALIZE_FRAGMENT | URI_NORMALIZE_PORT",
            ("absolute_segment", "relative_segment", "existing_libkml_test"),
        ),
    }
    parser_text = source.read_text()
    original = "uriNormalizeSyntaxA(uri_parser_private_->get_mutable_uri())"
    if parser_text.count(original) != 1:
        raise ValueError("Expected exactly one normalization call in the pinned libkml source")
    masks = {}
    for policy, (mask, cases) in compare.items():
        replacement = f"uriNormalizeSyntaxExA(uri_parser_private_->get_mutable_uri(), {mask})"
        changed_source = build / (policy + ".cc")
        changed_source.write_text(parser_text.replace(original, replacement))
        masks[policy] = observe_wrapper(
            clangxx, upstream, build, kml, includes, driver, library,
            changed_source, {case: CASES[case] for case in cases},
        )
    return masks


def observe_wrapper(clangxx, upstream, build, kml, includes, driver, library, source, cases):
    executable = build / source.stem
    command(
        clangxx, "-std=c++17", "-O2", "-Wno-deprecated-declarations",
        "-I", upstream / "include", "-I", build / "include",
        "-I", kml / "src", *includes, driver,
        source, kml / "src/kml/engine/kml_uri.cc", library, "-o", executable,
    )
    return {case: observe(command(executable, uri)) for case, uri in cases.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uriparser_checkout", type=Path)
    parser.add_argument("libkml_checkout", type=Path)
    parser.add_argument("boost_checkouts", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-uri-normalization-") as folder:
        result = observe_versions(
            Path(folder), args.uriparser_checkout.resolve(),
            args.libkml_checkout.resolve(), args.boost_checkouts.resolve(),
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
