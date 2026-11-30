"""Run the already proven PNG substitution inside a normal artifact delivery."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
from subprocess import run
import sys
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.files.png_chunks import digest
from benchmarks.support import ROOT, call

PROVIDER = Path(__file__).with_name("png_crc_provider.c")
FOLD = re.compile(
    r"^define internal i32 @(?P<symbol>mizume\.view\.fold\.\d+)"
    r"\(\{ ptr, i64 \} %view, i32 %initial\) \{\n.*?^\}", re.MULTILINE | re.DOTALL
)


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


def link_arguments(arguments):
    inputs = {"program.ll", "file_runtime.c"}
    positions = {Path(value).name: position for position, value in enumerate(arguments)
                 if Path(value).name in inputs}
    if "program.ll" not in positions:
        return None
    if set(positions) != inputs:
        raise ValueError("an approved PNG link needs its file runtime")
    normalized = list(arguments)
    normalized[arguments.index("-o") + 1] = "<output>"
    for name, position in positions.items():
        normalized[position] = name
    return positions, normalized


def approved_clang(recipe_path, arguments):
    recipe = json.loads(recipe_path.read_text())
    real = recipe["clang"]
    link = link_arguments(arguments)
    if link is not None:
        positions, normalized = link
        if normalized != recipe["arguments"]:
            raise ValueError("the PNG backend flags differ from the approved link")
        for name, position in positions.items():
            if digest(Path(arguments[position])) != recipe[name]:
                raise ValueError(f"{name} differs from the approved PNG link input")
        archive = Path(recipe["archive"])
        if digest(archive) != recipe["archive_sha256"] or digest(PROVIDER) != recipe["adapter_sha256"]:
            raise ValueError("the PNG provider or its adapter differs from the approved bytes")
        position = positions["program.ll"]
        llvm = Path(arguments[position])
        rewritten, original = substitute_checksum(llvm.read_text(), recipe["fold"])
        if original != recipe["fold_sha256"]:
            raise ValueError("the PNG fold differs from the approved definition")
        substituted = llvm.with_name("program.provider.ll")
        substituted.write_text(rewritten)
        arguments[position] = str(substituted)
        arguments.extend(["-x", "c", str(PROVIDER), "-x", "none", str(archive)])
    os.execv(real, [real, *arguments])


def install_backend(directory, recipe):
    directory.mkdir()
    approval = directory / "approval.json"
    approval.write_text(json.dumps(recipe))
    shim = directory / "clang"
    shim.write_text(f"""#!{sys.executable}
from pathlib import Path
import sys
sys.path.insert(0, {str(ROOT)!r})
from benchmarks.files.png_crc_publication import approved_clang
approved_clang(Path({str(approval)!r}), sys.argv[1:])
""")
    shim.chmod(0o700)
    return {"PATH": os.pathsep.join([str(directory), os.environ["PATH"]])}


def publish_with_provider(root, compiler, recipe, component, pure):
    directory = root / "kernel-publication"
    directory.mkdir()
    graph = directory / "program.spg.json"
    environment = install_backend(root / "approved-backend", recipe)
    with patch.dict(os.environ, environment):
        receipt = publish_component(compiler, graph, component)
    published = directory / component.parent.name
    if digest(graph) != digest(root / "program.spg.json") or digest(published) == digest(pure):
        raise ValueError("publication did not preserve the same graph and change the executable")

    # Give the trusted linker a wrong implementation to check that normal
    # publication observes the resulting executable before accepting it.
    bad_source = root / "wrong_crc.c"
    bad_source.write_text("#include <zlib.h>\nuLong ZEXPORT crc32_z("
                          "uLong seed, const Bytef *data, z_size_t length) { return seed; }\n")
    bad_archive = root / "wrong_crc.a"
    bad_object = bad_archive.with_suffix(".o")
    run([recipe["clang"], "-c", bad_source, "-o", bad_object], check=True)
    run(["ar", "-rcs", bad_archive, bad_object], check=True)
    wrong = dict(recipe, archive=str(bad_archive), archive_sha256=digest(bad_archive))
    original_graph = graph.read_bytes()
    original_executable = digest(published)
    failures = {}
    for name, approval, code, message in (
        ("wrong-checksum", wrong, "acceptance_failed", "the native run did not satisfy"),
        ("wrong-archive-pin", dict(recipe, archive_sha256="0" * 64),
         "backend_failed", "provider or its adapter differs"),
        ("wrong-ir-pin", dict(recipe, **{"program.ll": "0" * 64}),
         "backend_failed", "program.ll differs from the approved PNG link input"),
    ):
        directory = root / name
        environment = install_backend(directory, approval)
        with patch.dict(os.environ, environment):
            reply, issue = call(compiler, graph, "deliver", {
                "revision": 1, "edits": [], "output": name,
            })
        if not reply["isError"] or graph.read_bytes() != original_graph or (
                published.parent / name).exists() or digest(published) != original_executable:
            raise ValueError(f"the refused publication changed the graph or executable: {issue}")
        diagnostics = issue["diagnostics"]
        if not diagnostics or any(
                fault["code"] != code or message not in fault["message"] for fault in diagnostics):
            raise ValueError(f"the intended publication condition did not fail: {issue}")
        failures[name] = {"code": code, "checks_rejected": len(diagnostics)}
    return published, {
        "verified_cases": len(receipt["verified_requirements"]),
        "artifact_sha256": receipt["artifact"]["sha256"],
        "controls": failures,
    }
