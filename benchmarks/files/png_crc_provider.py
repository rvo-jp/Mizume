"""Calibrate a checksum provider by relinking one pinned PNG program outside the Kernel."""

from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from shutil import copyfile, which
from subprocess import check_output, run
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.files.png_chunks import COMPONENT, check, controls, digest, reference
from benchmarks.files.png_framing import trials
from benchmarks.files.png_crc_proof import select_fold, table, CASTAGNOLI
from benchmarks.support import ROOT

PROGRAM_REVISION = "bda2ea70"
PROVIDER = Path(__file__).with_suffix(".c")
FOLD = re.compile(
    r"^define internal i32 @(?P<symbol>mizume\.view\.fold\.\d+)"
    r"\(\{ ptr, i64 \} %view, i32 %initial\) \{\n.*?^\}", re.MULTILINE | re.DOTALL
)


def capture_link_inputs(root, compiler, clang):
    spy = root / "clang"
    capture = root / "capture"
    capture.mkdir()
    spy.write_text(f"""#!{sys.executable}
import json
import os
from pathlib import Path
from shutil import copyfile
import sys
args = sys.argv[1:]
capture = Path({str(capture)!r})
known = {{'program.ll', 'file_runtime.c'}}
if any(Path(value).name == 'program.ll' and Path(value).is_file() for value in args):
    for value in args:
        name = Path(value).name
        if name in known and Path(value).is_file():
            copyfile(value, capture / name)
    (capture / 'args.json').write_text(json.dumps(args))
os.execv({str(clang)!r}, [{str(clang)!r}, *args])
""")
    spy.chmod(0o700)
    directory = root / "source/png-chunks"
    directory.mkdir(parents=True)
    spec = directory / COMPONENT.name
    spec.write_bytes(check_output(
        ["git", "show", f"{PROGRAM_REVISION}:apps/png-chunks/{COMPONENT.name}"], cwd=ROOT))
    data = json.loads(spec.read_bytes())
    views = [node for node in data["nodes"].values() if node["kind"] == "fold_view"]
    if len(views) != 1:
        raise ValueError("expected one borrowed-view checksum in the pinned component")
    update = data["nodes"][str(views[0]["update"])]
    if data["nodes"][str(update["function"])]["name"] != "update_png_crc32":
        raise ValueError("the captured checksum is not the pinned CRC update")
    with patch.dict(os.environ, {"PATH": os.pathsep.join([str(root), os.environ["PATH"]])}):
        receipt = publish_component(compiler, root / "program.spg.json", spec)
    return capture, receipt, digest(spec)


def substitute_checksum(source, authorized_fold=None):
    functions = list(FOLD.finditer(source))
    if len(functions) != 1:
        raise ValueError("expected one borrowed-view checksum definition")
    original = functions[0]
    if authorized_fold is not None and original["symbol"] != f"mizume.view.fold.{authorized_fold}":
        raise ValueError("emitted fold does not match the proven node")
    replacement = """define internal i32 @%s({ ptr, i64 } %%view, i32 %%initial) {
entry:
  %%data = extractvalue { ptr, i64 } %%view, 0
  %%length = extractvalue { ptr, i64 } %%view, 1
  %%result = call i32 @mizume_probe_crc32(ptr %%data, i64 %%length, i32 %%initial)
  ret i32 %%result
}""" % original["symbol"]
    declaration = "\ndeclare i32 @mizume_probe_crc32(ptr, i64, i32)\n"
    rewritten = source[:original.start()] + replacement + source[original.end():]
    return rewritten + declaration, sha256(original.group().encode()).hexdigest()


def stage_archive(root, source, expected):
    archive = root / "libz-provider.a"
    copyfile(source, archive)
    if digest(archive) != expected:
        raise ValueError("native provider archive does not match the approved SHA-256")
    with archive.open("rb") as file:
        if file.read(8) != b"!<arch>\n":
            raise ValueError("native provider must be a self-contained ar archive")
    return archive


def linked_libraries(executable):
    if sys.platform == "darwin":
        output = check_output(["otool", "-L", executable], text=True)
        return [line.strip().split(" (", 1)[0] for line in output.splitlines()[1:]]
    output = check_output(["readelf", "-d", executable], text=True)
    return re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", output)


def link_provider(root, capture, clang, libraries, authorized_fold=None):
    source = (capture / "program.ll").read_text()
    updated, proof = substitute_checksum(source, authorized_fold)
    ir = capture / "program.provider.ll"
    ir.write_text(updated)
    executable = root / "png-provider"
    args = json.loads((capture / "args.json").read_text())
    outputs = args.index("-o")
    args[outputs + 1] = str(executable)
    by_name = {"program.ll": ir, "file_runtime.c": capture / "file_runtime.c"}
    for position, value in enumerate(args):
        if Path(value).name in by_name:
            args[position] = str(by_name[Path(value).name])
    run([clang, *args, "-x", "c", PROVIDER, "-x", "none", *libraries], check=True)
    return executable, proof


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rust", type=Path, required=True)
    parser.add_argument("--input", nargs=2, action="append", metavar=("FILE", "SHA256"), required=True)
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--prove", action="store_true")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--archive-sha256")
    args = parser.parse_args()
    if not __debug__:
        parser.error("fixture verification requires Python assertions")
    if args.rounds < 1:
        parser.error("rounds must be positive")
    if args.archive is not None or args.archive_sha256 is not None:
        if not (args.prove and args.archive and
                re.fullmatch(r"[0-9a-f]{64}", args.archive_sha256 or "")):
            parser.error("a pinned archive needs --prove, --archive and --archive-sha256")
        if sys.platform not in {"darwin", "linux"}:
            parser.error("pinned archive inspection requires macOS or Linux")
    clang = which("clang")
    if clang is None:
        parser.error("clang is required for this calibration")
    with TemporaryDirectory(prefix="mizume-crc-provider-") as temporary:
        root = Path(temporary).resolve()
        compiler = args.binary.resolve(strict=True)
        started = monotonic()
        capture, receipt, component_hash = capture_link_inputs(root, compiler, clang)
        setup = {"pure_publication_seconds": monotonic() - started}
        snapshot = root / "program.spg.json"
        link_input = capture / "program.ll"
        assembled_sha256 = digest(snapshot)
        llvm_sha256 = digest(link_input)
        selection = {"selected": True, "mode": "calibration"}
        if args.prove:
            nodes = json.loads(snapshot.read_text())["nodes"]
            started = monotonic()
            selection = select_fold(compiler, nodes, root / "actual-update")
            setup["selection_seconds"] = monotonic() - started
            if selection["selected"]:
                table_id, = [key for key, value in nodes.items()
                             if value["kind"] == "i32_table" and len(value["values"]) == 256]
                one_bit = deepcopy(nodes)
                one_bit[table_id]["values"][255] ^= 1
                polynomial = deepcopy(nodes)
                polynomial[table_id]["values"] = table(CASTAGNOLI)
                scope = deepcopy(nodes)
                scope[str(selection["update"])]["args"].reverse()
                rejected = {}
                for name, mutated in [("wrong-bit", one_bit), ("wrong-polynomial", polynomial),
                                      ("wrong-scope", scope)]:
                    refusal = select_fold(compiler, mutated, root / name)
                    assert not refusal["selected"], refusal
                    if mutated is scope:
                        assert refusal["reason"] == "update_is_not_a_direct_two_argument_call", refusal
                    else:
                        issue, = refusal["proof"]["outcome"]["diagnostics"]
                        assert issue["code"] == "result_equivalence_failed", issue
                        witness = issue["result_equivalence"]
                        assert witness["baseline_result"] != witness["candidate_result"], witness
                    rejected[name] = refusal
                selection["rejected_controls"] = rejected
        provider_checks = None
        checksum_ir_sha256 = None
        archive_identity = None
        programs = {"mizume_pure": [root / COMPONENT.parent.name]}
        if selection["selected"]:
            libraries = ["-lz"]
            if args.archive is not None:
                try:
                    archive = stage_archive(root, args.archive, args.archive_sha256)
                except (OSError, ValueError) as error:
                    parser.error(str(error))
                libraries = [archive]
            verify = root / "verify-provider"
            run([clang, "-O2", "-DMIZUME_CHECK_PROVIDER", PROVIDER, "-o", verify, *libraries], check=True)
            provider_checks = json.loads(check_output([verify]))
            if digest(snapshot) != assembled_sha256 or digest(link_input) != llvm_sha256:
                parser.error("the proven graph or its LLVM input changed before linking")
            started = monotonic()
            if args.archive is not None and digest(archive) != args.archive_sha256:
                parser.error("native provider archive changed before linking")
            candidate, checksum_ir_sha256 = link_provider(
                root, capture, clang, libraries, selection.get("fold"))
            setup["provider_relink_seconds"] = monotonic() - started
            if args.archive is not None:
                dependencies = linked_libraries(candidate)
                if any(re.match(r"libz(?:[.\-]|$)", Path(name).name) for name in dependencies):
                    parser.error("the statically linked binary still imports libz")
                archive_identity = dict(sha256=digest(archive), candidate_sha256=digest(candidate),
                                        dynamic_dependencies=dependencies)
            programs["mizume_zlib_provider"] = [candidate]
        rust = args.rust.resolve(strict=True)
        programs.update(rust_crc32fast=[rust], rust_zlib=[rust, "--zlib"])
        case = root / "controlled.png"
        for content in controls().values():
            case.write_bytes(content)
            expected = reference(BytesIO(content))
            for program, *flags in programs.values():
                check(program, case, expected, arguments=flags)
                check(program, "-", expected, input=content, arguments=flags)
        observations = []
        for filename, approved in args.input:
            source = Path(filename).resolve(strict=True)
            if digest(source) != approved:
                parser.error(f"the input {source.name} does not match the approved SHA-256")
            with source.open("rb") as file:
                expected = reference(file)
            assert expected[0] == 0, expected
            for program, *flags in programs.values():
                check(program, source, expected, arguments=flags)
                with source.open("rb") as file:
                    check(program, "-", expected, stdin=file, arguments=flags)
            sample = dict(input=source.name, bytes=source.stat().st_size, sha256=approved, **expected[1])
            if not args.check_only:
                sample.update(trials(programs, source, expected[1], args.rounds))
            observations.append(sample)
        result = dict(
            pinned_revision=PROGRAM_REVISION, compiler_sha256=digest(compiler), component_sha256=component_hash,
            replaced_fold_sha256=checksum_ir_sha256, provider_checks=provider_checks, controls=list(controls()),
            selection=selection, setup=setup, assembled_sha256=assembled_sha256, llvm_sha256=llvm_sha256,
            archive=archive_identity,
            pure_native_cases=len(receipt["verified_requirements"]),
            programs={name: digest(command[0]) for name, command in programs.items()},
            inputs=observations,
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
