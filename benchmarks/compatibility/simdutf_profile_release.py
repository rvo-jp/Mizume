"""Carry one C interface across three simdutf releases and two build profiles."""

from argparse import ArgumentParser
from ctypes import CDLL, c_char_p, c_size_t
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import platform
from statistics import median
from subprocess import run as subprocess_run
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.migration.retained_preflight import confirmation, project
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.provenance.simdutf_observations import build_revision, run


RELEASES = (
    ("v9.3.3", "59589cd3df6823cbfdbd253cde3377e7c3e1fe9b"),
    ("v9.4.0", "358e33c97848dda568c5b113e1be6acb8d63dfb9"),
    ("v9.5.0", "9064366fa571fac03bcd28db35af597e97fba842"),
)
PROFILE_FLAG = "-DSIMDUTF_FEATURE_BASE64=0"
POINTS, UNITS, BASE64 = ("product_points", "product_units", "product_encoded_length")
CORPUS = ("", "A", "abc", "A\0B", "cœur", "漢字", "𐀀", "cœur 😀", "漢字亜𐀀",
          "A" * 63 + "😀", "A" * 64 + "😀", "A" * 65 + "😀", "漢é😀" * 257)
LENGTHS = (0, 1, 2, 3, 4, 63, 64, 65, 255, 256, 4095)
DIRECT = {POINTS: "simdutf_count_utf8", UNITS: "simdutf_utf16_length_from_utf8"}
CPP = {name: f"simdutf::{symbol.removeprefix('simdutf_')}" for name, symbol in DIRECT.items()}
WRAPPED = {POINTS: "prepared_count_utf8", UNITS: "prepared_utf16_length", BASE64: "prepared_base64_length"}


@dataclass
class Provider:
    digest: str
    header: str
    symbols: dict[str, str]


def inputs(name):
    if name == BASE64:
        return [([{"size": size}], 4 * ((size + 2) // 3)) for size in LENGTHS]
    count = len if name == POINTS else lambda text: len(text.encode("utf-16-le")) // 2
    return [([list(text.encode())], count(text)) for text in CORPUS]


def c_signature(name, symbol, named=False):
    if name == BASE64:
        parameters = "size_t n" if named else "size_t"
    else:
        parameters = "const char *text, size_t n" if named else "const char *, size_t"
    return f"size_t {symbol}({parameters})"


def wrapper_code(exports, imports):
    result = []
    for name, symbol in exports.items():
        call = "n" if name == BASE64 else "text, n"
        result.append(f'extern "C" {c_signature(name, symbol, named=True)} '
                      f'{{ return {imports[name]}({call}); }}\n')
    return "".join(result)


def expected_abi(name):
    return {"params": ["size" if name == BASE64 else "const_char_bytes"], "returns": "size"}


def stage_provider(assets, label, source, raw, symbols, *, reduced, shim):
    path = assets / f"{label}.a"
    if shim:
        code = assets / f"{label}.cpp"
        native = {**CPP, BASE64: "simdutf::base64_length_from_binary"}
        code.write_text("#include <simdutf.h>\n" + wrapper_code(symbols, native))
        obj = code.with_suffix(".o")
        flags = [PROFILE_FLAG] if reduced else []
        run("clang++", "-std=c++17", "-O3", "-I", source / "include", *flags, "-c", code, "-o", obj)
        run("libtool", "-static", "-D", "-o", path, obj, raw)
        header = "#include <stddef.h>\n" + "".join(
            f"{c_signature(name, symbol)};\n" for name, symbol in symbols.items())
    else:
        path.write_bytes(raw.read_bytes())
        header = (source / "include/simdutf_c.h").read_text()
    digest = sha256(path.read_bytes()).hexdigest()
    path.replace(assets / f"{digest}.a")
    return Provider(digest, header, symbols)


def grade(artifact, names):
    package = CDLL(str(artifact))
    passed = 0
    for name in names:
        function = getattr(package, name)
        function.argtypes = (c_size_t,) if name == BASE64 else (c_char_p, c_size_t)
        function.restype = c_size_t
        for (argument,), expected in inputs(name):
            if name == BASE64:
                actual = function(argument["size"])
            else:
                data = bytes(argument)
                actual = function(data, len(data))
            if actual != expected:
                raise ValueError((name, expected, actual))
            passed += 1
    return passed


def source_controls(root, source, archive, *, reduced):
    flags = [PROFILE_FLAG] if reduced else []
    outcomes = {}
    for kind, symbols, header in (("cpp_c_api", DIRECT, "simdutf_c.h"), ("cpp", CPP, "simdutf.h")):
        input_path = root / f"{kind}.cpp"
        input_path.write_text(f"#include <{header}>\n" + wrapper_code({name: name for name in symbols}, symbols))
        output = root / library_name(kind)
        command = ["clang++", "-std=c++17", "-O2", *SHARED_COMPILER_OPTIONS, "-I", source / "include",
                   *flags, input_path, archive, "-o", output]
        attempt = subprocess_run(command, check=False, capture_output=True, text=True, timeout=30)
        expected_link = kind == "cpp" or not reduced
        if (attempt.returncode == 0) != expected_link:
            raise ValueError((kind, expected_link, attempt.stderr))
        if not expected_link and not all(symbol in attempt.stderr for symbol in DIRECT.values()):
            raise ValueError((kind, attempt.stderr))
        outcomes[kind] = dict(linked=expected_link, cases=grade(output, symbols) if expected_link else 0)
    wrapper = root / "rust_c_api.rs"
    declarations = "".join(f"    fn {symbol}(text: *const c_char, n: usize) -> usize;\n"
                           for symbol in DIRECT.values())
    exports = "".join(f'#[unsafe(no_mangle)]\npub unsafe extern "C" fn {name}(text: *const c_char, n: usize) '
                      f'-> usize {{ unsafe {{ {symbol}(text, n) }} }}\n' for name, symbol in DIRECT.items())
    wrapper.write_text(f'use std::ffi::c_char;\nunsafe extern "C" {{\n{declarations}}}\n{exports}')
    output = root / library_name("rust_c_api")
    command = ["rustc", "--edition=2024", "-O", "--crate-type=cdylib", "-L", f"native={archive.parent}",
               "-l", "static=simdutf", "-l", "dylib=c++", wrapper, "-o", output]
    attempt = subprocess_run(command, check=False, capture_output=True, text=True, timeout=30)
    if (attempt.returncode == 0) != (not reduced):
        raise ValueError(("rust_c_api", reduced, attempt.stderr))
    if reduced and not all(symbol in attempt.stderr for symbol in DIRECT.values()):
        raise ValueError(("rust_c_api", attempt.stderr))
    outcomes["rust_c_api"] = dict(linked=not reduced, cases=0 if reduced else grade(output, DIRECT))
    return outcomes


def add_api(edit, name, symbol, archive):
    signature = expected_abi(name)
    declaration = dict(kind="c_import", symbol=symbol, signature=signature, archive={"dependency": archive})
    imported = edit.node(**declaration)
    parameter = edit.node("parameter", name="input", ty="size" if name == BASE64 else "byte_view")
    body = edit.node("unsafe_c_call", args=[edit.read(parameter)], **{"import": imported})
    function = edit.node("function", name=name, params=[parameter], returns="size", result=body,
                         body=edit.node("block", statements=[]))
    boundary = edit.node("c_export", symbol=name, function=function, signature=signature)
    for index, (arguments, answer) in enumerate(inputs(name)):
        edit.node("requirement", statement=f"Preserve {name} at input {index}", targets=[boundary],
                  retained=True, inputs=arguments, expected_result={"size": answer})
    return function, imported, declaration, body


def checkpoint(graph, message):
    root = graph.parent
    git(root, "add", "provider.h", graph.name)
    git(root, "commit", "--quiet", "-m", message)
    return git(root, "rev-parse", "HEAD").stdout.strip()


def install_policy(graph, provider, archive, header_commit, previous=None):
    policy = graph.parent / "policy.json"
    data = dict(format=1, artifact="dylib", retain_native_preflight=True, native_headers=[dict(
        archive=archive, sha256=provider.digest, commit=header_commit, header="provider.h", files=["provider.h"],
        return_from=[{"export": name, "import": symbol} for name, symbol in provider.symbols.items()],
    )])
    if previous is not None:
        data["preserve_from"] = previous
    policy.write_text(json.dumps(data))
    return policy


def release(binary, graph, archives, policy, request, order, names):
    snapshot = graph.read_bytes()
    output = graph.parent / request["output"]
    common = None
    measurements = {}
    for arm in order:
        graph.write_bytes(snapshot)
        output.unlink(missing_ok=True)
        with project(binary, graph, policy, MIZUME_NATIVE_ARCHIVES=str(archives)) as tool:
            preview, preflight = tool(dict(request, dry_run=True, retain_preflight=arm == "retained"))
            assert graph.read_bytes() == snapshot and not output.exists()
            args = (confirmation(preview) if arm == "retained"
                    else dict(request, expected_preflight_sha256=preview["preflight_sha256"]))
            accepted, elapsed = tool(args)
        blob = output.read_bytes()
        digest = sha256(blob).hexdigest()
        assert accepted["artifact"]["sha256"] == digest and accepted["artifact"]["status"] == "published"
        independently_loaded = output.with_stem(f"{output.stem}-{arm}")
        independently_loaded.write_bytes(blob)
        passed = grade(independently_loaded, names)
        assert len(accepted["verified_requirements"]) == passed
        candidate = (accepted, graph.read_bytes(), blob)
        common = common or candidate
        assert candidate == common
        measurements[arm] = dict(preflight_ms=preflight, approval_ms=elapsed, artifact_sha256=digest,
                                 graph_sha256=sha256(candidate[1]).hexdigest(), verified_cases=passed)
    return measurements


def series(binary, root, archives, providers, stripped, order):
    root.mkdir()
    graph, header = root / "product.spg.json", root / "provider.h"
    edit = GraphEdits()
    pin = dict(kind="native_archive", name="simdutf", sha256=providers[0].digest)
    archive = edit.node(**pin)
    declarations = [add_api(edit, name, symbol, archive) for name, symbol in DIRECT.items()]
    members = [entry[0] for entry in declarations]
    module = edit.node("module", name="public", functions=members, exports=members)
    edit.commit(binary, graph)
    header.write_text(providers[0].header)
    git(root, "init", "--quiet")
    previous = checkpoint(graph, "Approve the original C interface")

    results = []
    for stage, provider in enumerate(providers):
        snapshot = graph.read_bytes()
        original = json.loads(snapshot)
        revision, changes, approved_header = original["revision"], [], previous
        if stage:
            header.write_text(provider.header)
            approved_header = checkpoint(graph, f"Approve header for stage {stage + 1}")
            changes.append(dict(op="replace", id=archive, node=dict(pin, sha256=provider.digest)))
        if stage == 1:
            # The unadapted reduced archive still includes the upstream public header.
            missing = install_policy(graph, stripped, archive, previous, previous)
            with project(binary, graph, missing, MIZUME_NATIVE_ARCHIVES=str(archives)) as tool:
                tool(dict(revision=revision, output=library_name("unadapted"), dry_run=True, edits=[
                    dict(op="replace", id=archive, node=dict(pin, sha256=stripped.digest)),
                ]), code="missing_native_symbol")
            assert graph.read_bytes() == snapshot
            changes.extend(dict(op="replace", id=target, node=dict(node, symbol=symbol))
                           for (_, target, node, _), symbol in zip(declarations, provider.symbols.values(), strict=True))
        if stage == 2:
            addition = GraphEdits(revision, original["next_id"])
            function, _, _, _ = add_api(addition, BASE64, provider.symbols[BASE64], archive)
            revised = [*members, function]
            changes.extend(addition.requests[1:])
            changes.append(dict(op="replace", id=module, node=dict(kind="module", name="public",
                                                                  functions=revised, exports=revised)))
        policy = install_policy(graph, provider, archive, approved_header, previous if stage else None)
        if stage == 1:
            _, _, _, point = declarations[0]
            _, other_import, _, _ = declarations[1]
            swapped = dict(original["nodes"][str(point)], **{"import": other_import})
            with project(binary, graph, policy, MIZUME_NATIVE_ARCHIVES=str(archives)) as tool:
                tool(dict(revision=revision, output=library_name("wrong"), dry_run=True, edits=[
                    *changes, dict(op="replace", id=point, node=swapped),
                ]), code="unproven_native_export_result")
            assert graph.read_bytes() == snapshot
        request = dict(revision=revision, output=library_name(f"product-{stage + 1}"), edits=changes)
        results.append(release(binary, graph, archives, policy, request, order, provider.symbols))
        published = json.loads(graph.read_bytes())["nodes"]
        for key, node in original["nodes"].items():
            if node["kind"] == "requirement":
                assert published[key] == node
        if stage:
            previous = checkpoint(graph, f"Publish stage {stage + 1}")
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path, help="simdutf Git checkout with the three tagged commits")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.repetitions < 1 or platform.system() != "Darwin":
        parser.error("this calibration uses macOS libtool and at least one repetition")
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-simdutf-profiles-") as directory:
        root = Path(directory).resolve()
        archives = root / "archives"
        archives.mkdir()
        providers, controls = [], []
        for index, (tag, commit) in enumerate(RELEASES):
            for reduced in (False, True):
                build = root / f"{tag}-{'reduced' if reduced else 'full'}"
                options = ["-DSIMDUTF_CXX_STANDARD=17"]
                if reduced:
                    options.append(f"-DCMAKE_CXX_FLAGS={PROFILE_FLAG}")
                build_revision(args.upstream.resolve(), build, "clang++", commit, options)
                archive = build / "out/src/libsimdutf.a"
                controls.append(dict(tag=tag, commit=commit, reduced=reduced,
                                     archive_sha256=sha256(archive.read_bytes()).hexdigest(),
                                     results=source_controls(build, build, archive, reduced=reduced)))
                if (index, reduced) == (0, False):
                    providers.append(stage_provider(archives, "approved-0", build, archive, DIRECT,
                                                    reduced=False, shim=False))
                elif (index, reduced) == (1, True):
                    stripped = stage_provider(archives, "unadapted", build, archive, DIRECT,
                                              reduced=True, shim=False)
                    symbols = {name: WRAPPED[name] for name in DIRECT}
                    providers.append(stage_provider(archives, "approved-1", build, archive, symbols,
                                                    reduced=True, shim=True))
                elif (index, reduced) == (2, False):
                    providers.append(stage_provider(archives, "approved-2", build, archive, WRAPPED,
                                                    reduced=False, shim=True))
        rows = [series(binary, root / f"trial-{index}", archives, providers, stripped,
                       ("retained", "replay") if index % 2 else ("replay", "retained"))
                for index in range(args.repetitions)]
    timings = [{arm: {name: median(row[stage][arm][name] for row in rows)
                      for name in ("preflight_ms", "approval_ms")}
                for arm in ("replay", "retained")} for stage in range(len(providers))]
    versions = {tool: run(tool, "--version").decode().splitlines()[0] for tool in ("clang++", "rustc", "cmake")}
    print(json.dumps(dict(host=platform.platform(), tools=versions, source_link_checks=controls,
                          approved_archives=[provider.digest for provider in providers],
                          identical_receipts=True, medians=timings, trials=rows), indent=2))


if __name__ == "__main__":
    main()
