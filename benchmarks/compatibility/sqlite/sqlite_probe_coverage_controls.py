"""Select the native persistence probe's entries from the linked C++ and Rust controls."""

import re
import subprocess

from benchmarks.compatibility.sqlite.sqlite_finalize import BASE
from benchmarks.compatibility.zlib.zlib_count_contract import command
from benchmarks.native.native_format import exported_symbols
from benchmarks.review.zlib_source_export_results import ALIAS, DEFINITION, SYMBOL, build


CALLEE = re.compile(rf"\b(?:call|invoke)\b[^\n]*?@({SYMBOL})\(")
I32_EXPORT = re.compile(rf"^define [^\n]*?\bi32 @({SYMBOL})\(i32(?: [^,()\n]*)?\)", re.M)
I32_ALIAS = re.compile(rf"^@({SYMBOL}) = [^\n]*?\balias i32 \(i32\), ptr @({SYMBOL})$", re.M)


def direct_users(ir, engine_call):
    callers = {}
    for symbol, body in DEFINITION.findall(ir):
        for called in CALLEE.findall(body):
            callers.setdefault(called, []).append(symbol)
    for alias, target in ALIAS.findall(ir):
        callers.setdefault(target, []).append(alias)
    users, pending = {engine_call}, [engine_call]
    while pending:
        for caller in callers.get(pending.pop(), ()):
            if caller not in users:
                users.add(caller)
                pending.append(caller)
    return users


def source(arm, variant):
    if arm == "rust":
        mode = "mode: c_int, _flags: c_int" if variant == "bad_abi" else "mode: c_int"
        result = {
            "missing_write": "if mode == 0 { 0 } else { statement_result(mode) }",
            "detached": "mode.wrapping_mul(5)",
        }.get(variant, "statement_result(mode)")
        entries = f"""
#[unsafe(no_mangle)]
pub extern "C" fn write_job(mode: c_int) -> c_int {{ statement_result(mode) }}
#[unsafe(no_mangle)]
pub extern "C" fn store_job({mode}) -> c_int {{ {result} }}
#[unsafe(no_mangle)]
pub extern "C" fn library_version() -> c_int {{ 7 }}
"""
        extension = "rs"
    else:
        mode = "int mode, int" if variant == "bad_abi" else "int mode"
        result = {
            "missing_write": "mode == 0 ? 0 : statement_result(mode)",
            "detached": "static_cast<int>(static_cast<unsigned>(mode) * 5u)",
        }.get(variant, "statement_result(mode)")
        entries = f"""
extern "C" int write_job(int mode) {{ return statement_result(mode); }}
extern "C" int store_job({mode}) {{ return {result}; }}
extern "C" int library_version() {{ return 7; }}
"""
        extension = "cpp"
    return (BASE / f"sqlite_finalize_control.{extension}").read_text() + entries


def compare(work, include, archive, probe, expected):
    report = {}
    for arm in ("rust", "cpp"):
        root = work / f"{arm}-coverage"
        root.mkdir()
        observations = {}
        for variant in ("correct", "missing_write", "bad_abi", "detached"):
            image, lowered, _ = build(arm, root, source(arm, variant), include, archive, variant)
            ir = lowered.read_text()
            defined = {symbol for symbol, _ in DEFINITION.findall(ir)} | {alias for alias, _ in ALIAS.findall(ir)}
            exports = exported_symbols(image) & defined
            assert "library_version" in exports
            users = exports & direct_users(ir, "fixture_statement")
            if variant == "correct":
                approved = users
            if variant == "detached":
                assert "store_job" not in users
                users |= approved
            selected = sorted(users)
            assert selected == expected, (arm, variant, selected)
            accepted_abis = set(I32_EXPORT.findall(ir)) | {alias for alias, _ in I32_ALIAS.findall(ir)}
            bad = sorted(set(selected) - accepted_abis)
            if variant == "bad_abi":
                assert bad == ["store_job"], (arm, bad)
                observations[variant] = dict(rejected=bad)
                continue
            assert not bad, (arm, variant, bad)
            manifest = root / "c-exports.txt"
            manifest.write_text("\n".join(selected) + "\n")
            if variant in ("missing_write", "detached"):
                result = subprocess.run([probe, image, manifest], cwd=root, capture_output=True, timeout=30)
                assert result.returncode == 41, (arm, result)
                observations[variant] = dict(probe_exit=result.returncode)
            else:
                command([probe, image, manifest], root)
                observations[variant] = dict(checked_c_exports=selected, probe_exit=0)
        report[arm] = observations
    return report
