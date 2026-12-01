"""Test the capability branches in ordinary Linux arm64 emissions."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zlib import crc32

from benchmarks.files.components import publish_component
from benchmarks.support import GraphEdits, ROOT, call
from .probe import CAPTURE, COMPONENT, accepted, wrap

SHA = 64
CRC = 128


def compile_probe(work, stem, body, *sources, feature_probe=False):
    source = work / (stem + ".ll")
    target = work / stem
    source.write_text(body)
    flags = ["-DMIZUME_LINUX_FEATURE_TEST", "-Wl,--wrap=getauxval"] if feature_probe else []
    run(["/usr/bin/clang", "-O2", "-Wno-override-module", *flags, "-x", "ir", source,
         "-x", "c", *sources, "-o", target], check=True, timeout=45)
    return target


def instrument(module, sha, crc):
    declarations = []
    for kind, function in (("sha", sha), ("crc", crc)):
        if function is not None:
            symbol = f"mizume_observe_{kind}"
            pattern = rf"(^define internal [^\n]+ @{re.escape(function)}\([^\n]+\nentry:\n)"
            module, changes = re.subn(pattern, rf"\1  call void @{symbol}()\n", module, flags=re.M)
            assert changes == 1, (function, changes)
            declarations.append(f"declare void @{symbol}()")
    return module + "\n" + "\n".join(declarations) + "\n"


def verify_runs(target, masks, arguments, expected_output):
    counts = {}
    for mask, sha_count, crc_count in masks:
        completed = run([target, *arguments], check=True, capture_output=True, timeout=25,
                        env={**os.environ, "MIZUME_PROBE_FEATURES":str(mask)})
        assert completed.stdout == expected_output
        assert completed.stderr == f"1 {sha_count} {crc_count}\n".encode(), (mask, completed)
        counts[str(mask)] = [1, sha_count, crc_count]
    return counts


def extended_component(directory):
    directory.mkdir(parents=True)
    a = GraphEdits()
    block = bytes(range(64))
    call = lambda f, *xs: a.node("call", function=f, args=list(xs))
    hashed = call(4005, call(4003, call(4002, call(4001),
                  a.node("byte_view_literal", bytes=list(block)))), a.integer(0))
    expected = int.from_bytes(sha256(block).digest()[:4], "big", signed=True)
    sha_ok = a.binary("equal", hashed, a.integer(expected))
    payload = bytes(range(65))
    state, octet = a.parameters(["crc", "byte"])
    folded = a.node("fold_view", view=a.node("byte_view_literal", bytes=list(payload)),
                    initial=a.integer(-1), state=state, byte=octet,
                    update=call(2001, a.read(state), a.read(octet)))
    complement = crc32(payload) ^ 0xffffffff
    crc_state = int.from_bytes(complement.to_bytes(4, "little"), "little", signed=True)
    crc_ok = a.binary("equal", folded, a.integer(crc_state))
    both = a.binary("and", sha_ok, crc_ok)
    result = a.node("if_value", returns="i32", condition=both,
                    when_true=a.integer(0), when_false=a.integer(65))
    entry = a.function("verify_instructions", [], result)
    a.node("requirement", statement="Match independently calculated SHA-256 and IEEE CRC-32.",
           targets=[entry], retained=True, argv=[], exit_code=0)
    source = directory / "both.component.json"
    sha_dep = json.loads(COMPONENT.read_text())["dependencies"][0]
    zip_component = ROOT / "apps/zip-store/store.component.json"
    crc_dep = next(dep for dep in json.loads(zip_component.read_text())["dependencies"]
                   if dep["module"] == "crc32")
    source.write_text(json.dumps(dict(format=1, entry=entry, dependencies=[sha_dep,crc_dep],
                                   nodes={str(i):edit["node"] for i,edit in enumerate(a.requests[1:],1)})))
    return source


def verify_crc(work, module):
    globals_ = re.findall(
        r"^(?:@mizume\.arm64\.hwcap =|@mizume\.crc32\.tables =|"
        r"declare (?:dso_local i64 @getauxval|i32 @llvm\.aarch64\.crc32)).*$",
        module, re.M,
    )
    functions = re.findall(
        r"^define internal (?:void @mizume\.arm64\.load_hwcap|"
        r"i32 @mizume\.(?:view\.crc32|crc32\.(?:byte|word))[^\n(]*)\(.*?\n}",
        module, re.M | re.S,
    )
    assert len(globals_) == 5 and len(functions) == 8
    support = """
define void @mizume_probe_load_features() {
  call void @mizume.arm64.load_hwcap()
  ret void
}
define i32 @crc_fold_check(ptr %data, i64 %length, i32 %seed) {
  %first = insertvalue {ptr,i64} poison, ptr %data, 0
  %view = insertvalue {ptr,i64} %first, i64 %length, 1
  %crc = call i32 @mizume.view.crc32({ptr,i64} %view, i32 %seed)
  ret i32 %crc
}
"""
    body = instrument("\n".join([*globals_, *functions, support]), None, "mizume.view.crc32.hw")
    crc_probe = compile_probe(work, "crc-probe", body, Path(__file__).with_name("crc_basis.c"),
                              Path(__file__).with_name("features.c"), "-lz", feature_probe=True)
    return verify_runs(crc_probe, [(CRC,0,498),(SHA,0,0)], [], b"498\n")


def check_reserved_symbol(compiler, graph, work):
    assets = work / "archives"
    assets.mkdir()
    provider = assets / "provider.c"
    provider.write_text("int included(void) { return 0; }\n"
                        "unsigned long getauxval(unsigned long key) { return 0; }\n")
    obj, archive = assets / "a.o", assets / "pinned.a"
    run(["/usr/bin/clang", "-c", provider, "-o", obj], check=True)
    run(["/usr/bin/ar", "crD", archive, obj], check=True)
    digest = sha256(archive.read_bytes()).hexdigest()
    archive.rename(assets / f"{digest}.a")
    data = json.loads(graph.read_text())
    a = GraphEdits(data["revision"], data["next_id"])
    archive_ref = a.node("native_archive", name="provider", sha256=digest)
    entry = data["nodes"][str(data["entry"])]
    native = a.node("c_import", symbol="included", archive={"dependency":archive_ref},
                    signature=dict(params=[], returns="i32"))
    value = a.node("unsafe_c_call", args=[], **{"import":native})
    body = data["nodes"][str(entry["body"])]
    body["statements"].append(a.node("discard", value=value))
    requests = a.requests[1:] + [dict(op="replace", id=entry["body"], node=body)]
    accepted(compiler,graph,"apply",dict(revision=data["revision"], edits=requests))
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
        reply, refusal = call(compiler, graph, "build", dict(output="conflict"))
    assert reply["isError"], refusal
    issue, = refusal["diagnostics"]
    assert issue["code"] == "native_runtime_symbol_conflict" and "getauxval" in issue["message"], issue
    assert not (graph.parent / "conflict").exists()
    return True


def probe_linux(compiler):
    with TemporaryDirectory(prefix="mizume-sha-linux-feature-proof-") as folder:
        work = Path(folder).resolve()
        script = work / "clang"
        script.write_text(CAPTURE)
        script.chmod(0o700)
        graph, ir = work / "sha.spg.json", work / "program.ll"
        features = Path(__file__).with_name("features.c")
        c_probe = Path(__file__).with_name("probe.c")
        with patch.dict(os.environ, {"MIZUME_SHA_CAPTURE":str(work),
                                     "PATH":str(work)+os.pathsep+os.environ["PATH"]}):
            receipt = publish_component(compiler,graph,COMPONENT)
            assert len(receipt["verified_requirements"]) == 15
            sha_ir = ir.read_text()
            (work / "sha_runtime.c").write_bytes((work / "file_runtime.c").read_bytes())
            combined = work / "both.spg.json"
            both = publish_component(compiler,combined,extended_component(work / "recipe" / "both"))
            assert len(both["verified_requirements"]) == 1
            both_ir = ir.read_text()
            assert both["crc32_builtin"]["implementation"] == "aarch64_dispatch"
            zip_app = ROOT / "apps/zip-store/store.component.json"
            receipt = publish_component(compiler, work / "zip.spg.json", zip_app)
            assert receipt["crc32_builtin"]["implementation"] == "aarch64_dispatch"
            crc_ir = ir.read_text()
        for module in (sha_ir,both_ir):
            assert module.count("call i64 @getauxval(i64 16)") == 1
            assert module.count("call void @mizume.arm64.load_hwcap()") == 1
            assert '"target-features"="+sha2"' in module
        assert '"target-features"="+crc"' in both_ir
        saved = json.loads(graph.read_bytes())
        (function, recipe), = ((int(i),n) for i,n in saved["nodes"].items()
                               if n["kind"]=="function" and n["name"]=="sha256_compress")
        state = recipe["returns"]["record"]
        runtime = work / "sha_runtime.c"
        sha_helper = f"mizume.sha256.hw.{function}"
        checks_ir = wrap(sha_ir,function,state) + """
define void @mizume_probe_load_features() {
  call void @mizume.arm64.load_hwcap()
  ret void
}
"""
        checks_ir = instrument(checks_ir,sha_helper,None)
        checks = compile_probe(work,"state-probe",checks_ir, runtime, c_probe, features,
                               "-DMIZUME_BYTE_LIMIT=8388608", "-DMIZUME_HANDLE_SIGPIPE",
                               feature_probe=True)
        state_counts = verify_runs(checks, [(SHA,4097,0),(0,0,0)], [], b"4294\n")

        payload = work / "input"
        payload.write_bytes(bytes(range(128)))
        cli = compile_probe(work,"cli-probe",instrument(sha_ir,sha_helper,None),runtime,features,
                            "-DMIZUME_BYTE_LIMIT=8388608","-DMIZUME_HANDLE_SIGPIPE",feature_probe=True)
        cli_counts = verify_runs(cli, [(SHA,2,0),(0,0,0)], [payload], sha256(payload.read_bytes()).hexdigest().encode()+b"\n")

        (both_sha,) = re.findall(r"^define internal .* @(mizume\.sha256\.hw\.\d+)\(", both_ir, re.M)
        both_body = instrument(both_ir,both_sha,"mizume.view.crc32.hw")
        mixed = compile_probe(work,"mixed-probe",both_body,features,feature_probe=True)
        both_counts = verify_runs(mixed, [(0,0,0),(SHA,1,0),(CRC,0,1),(SHA|CRC,1,1)], [], b"")
        machine = run(["/usr/bin/objdump", "-d", checks], check=True, capture_output=True, text=True).stdout
        assert re.search(r"\bsha256h\s", machine) and re.search(r"\bsha256su1\s", machine)
        return dict(compiler_sha256=sha256(compiler.read_bytes()).hexdigest(),
                    sha_boundary_cases_per_route=4294, query_sha_crc_counts=dict(
                        raw_state=state_counts, argument_entry=cli_counts, no_argument_mixed_entry=both_counts),
                    crc_boundary_cases_per_route=498,
                    crc_queries_and_routes=verify_crc(work,crc_ir),
                    sha_only_link_collision=check_reserved_symbol(compiler,graph,work),
                    actual_emitted_ir_sha256=sha256(sha_ir.encode()).hexdigest())


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler",type=Path)
    args = parser.parse_args()
    print(json.dumps(probe_linux(args.compiler.resolve()),indent=2))
