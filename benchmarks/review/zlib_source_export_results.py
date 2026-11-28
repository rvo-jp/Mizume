"""Audit the returned C status in compiler output tied to the linked control."""

import re
from hashlib import sha256
from time import perf_counter

from benchmarks.compatibility.zlib.zlib_count_contract import command
from benchmarks.compatibility.zlib.zlib_count_workflow import grade_counts
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, exported_symbols, library_name
from benchmarks.review.zlib_source_repair import adapter, check_contract


SYMBOL = r'[-a-zA-Z0-9$._]+'
VALUE = rf'%{SYMBOL}'
DEFINITION = re.compile(rf'^define [^\n]*?@({SYMBOL})\([^\n]*\{{\n(.*?)^\}}', re.M | re.S)
ALIAS = re.compile(rf'^@({SYMBOL}) = [^\n]*?\balias\b[^\n]*\bptr @({SYMBOL})\s*$', re.M)
CALL = re.compile(rf'^\s*({VALUE}) = (?:(?:musttail|tail|notail) )?call\b[^\n]*?@({SYMBOL})\(', re.M)
RETURN = re.compile(r'^\s*ret\s+(.*?)\s*$', re.M)
RETURNS_CALL = re.compile(rf'^i32 ({VALUE})(?:,.*)?$')
VARIANTS = ("direct", "extracted", "obsolete", "reassigned", "missing_export", "assigned_once")


def result_source(lowered, entry, imported_symbols):
    """Follow a scalar SSA result through direct calls in the emitted wrappers."""
    bodies = dict(DEFINITION.findall(lowered))
    aliases = dict(ALIAS.findall(lowered))
    visited = set()
    while entry not in visited:
        if entry in imported_symbols and entry not in bodies and entry not in aliases:
            return entry
        visited.add(entry)
        if entry in aliases:
            entry = aliases[entry]
            continue
        if entry not in bodies:
            return None
        returns = RETURN.findall(bodies[entry])
        if not returns:
            return None
        values = dict(CALL.findall(bodies[entry]))
        sources = set()
        for expression in returns:
            reference = RETURNS_CALL.fullmatch(expression)
            if reference is None or reference[1] not in values:
                return None
            sources.add(values[reference[1]])
        if len(sources) != 1:
            return None
        entry = sources.pop()
    return None


def source_text(arm, rule, old, other, variant):
    public = rule["export"]
    updated = "updated_decoder"
    previous = "compatibility_decoder"
    if variant == "extracted":
        updated = "extracted_decoder"
    primary = public if variant != "missing_export" else "renamed_decode_counts"

    def implementation(symbol, name, private):
        template = adapter(arm, symbol, ("written", "consumed")).decode()
        template = template.replace(f'fn {public}(', f'fn {name}(').replace(f'int32_t {public}(', f'int32_t {name}(')
        if arm == "rust":
            if private:
                template = template.replace("#[unsafe(no_mangle)]", "#[inline(never)]")
            return f"mod {name}_impl {{\n{template}}}\n"
        if private:
            template = template.replace(f'extern "C" int32_t {name}', f'[[gnu::noinline]] static int32_t {name}')
        return template

    def invoke(name):
        args = "out, capacity, input, total"
        if arm == "rust":
            return f"unsafe {{ {name}_impl::{name}({args}) }}"
        return f"{name}({args})"

    def export(name, expression):
        if arm == "rust":
            return f'''
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {name}(out: *mut u8, capacity: *mut usize, input: *const u8, total: *mut usize) -> i32 {{
    {expression}
}}
'''
        return f'''
extern "C" int32_t {name}(uint8_t *out, std::size_t *capacity, const uint8_t *input, std::size_t *total) {{
    {expression}
}}
'''

    def returning(name):
        value = invoke(name)
        return value if arm == "rust" else f"return {value};"

    old_code = implementation(old, previous, True)
    new_code = implementation(rule["import"], updated, True)
    witness_code = export(other, returning(updated))
    if variant == "direct":
        direct = implementation(rule["import"], public, False)
        return direct + new_code + witness_code
    if variant in ("extracted", "missing_export"):
        body = returning(updated)
    elif variant == "obsolete":
        body = returning(previous)
    elif variant == "assigned_once":
        if arm == "rust":
            body = f"let mut status = 0; status = {invoke(updated)}; status"
        else:
            body = f"int32_t status = 0; status = {invoke(updated)}; return status;"
    else:
        if arm == "rust":
            body = f"""
    let (available, input_size) = unsafe {{ (*capacity, *total) }};
    let mut status = {invoke(updated)};
    unsafe {{ *capacity = available; *total = input_size; }}
    status = {invoke(previous)};
    status
"""
        else:
            body = f"""
    const auto available = *capacity, input_size = *total;
    auto status = {invoke(updated)};
    *capacity = available;
    *total = input_size;
    status = {invoke(previous)};
    return status;
"""
    return old_code + new_code + witness_code + export(primary, body)


def build(arm, root, code, include, archive, variant):
    source = root / ("decoder.rs" if arm == "rust" else "decoder.cpp")
    source.write_text(code)
    lowered = root / f"{variant}.ll"
    image = root / library_name(variant)
    started = perf_counter()
    if arm == "rust":
        command(["rustc", "--edition=2024", "--crate-type", "cdylib", "-O", source,
                 f"--emit=llvm-ir={lowered},link={image}", "-C", f"link-arg={archive}"], root)
    else:
        command(["clang++", "-std=c++17", "-O2", "-S", "-emit-llvm", "-I", include,
                 source, "-o", lowered], root)
        command(["clang++", "-O2", *SHARED_COMPILER_OPTIONS, lowered, archive, "-o", image], root)
    return image, lowered, perf_counter() - started


def compare(binary, root, contract, header, old, new, cases, rule, other):
    reports = {}
    expected = {
        "direct": new["symbol"], "extracted": new["symbol"], "obsolete": old["symbol"],
        "reassigned": old["symbol"], "missing_export": None, "assigned_once": new["symbol"],
    }
    imported_symbols = {old["symbol"], new["symbol"]}
    for arm in ("rust", "cpp"):
        project = root / f"{arm}-export-result"
        project.mkdir()
        rows = {}
        for variant in VARIANTS:
            code = source_text(arm, rule, old["symbol"], other, variant)
            image, lowered, build_seconds = build(arm, project, code, root / new["version"], new["archive"], variant)
            ir = lowered.read_text()
            exports = exported_symbols(image)
            if (rule["export"] in exports) != (variant != "missing_export") or other not in exports:
                raise ValueError("the linked image must contain the observed C boundary", arm, variant)
            begun = perf_counter()
            observed = result_source(ir, rule["export"], imported_symbols)
            witness = result_source(ir, other, imported_symbols)
            verified_seconds = perf_counter() - begun
            if observed != expected[variant] or witness != rule["import"]:
                raise ValueError("compiler return slices must distinguish both APIs", arm, variant, observed, witness)
            exported = other if variant == "missing_export" else rule["export"]
            independent = grade_counts(image, cases, old["observations"], symbol=exported)[exported]
            checks = (None if variant == "missing_export"
                      else check_contract(binary, project, contract, header, image))
            if checks is not None and checks != dict(verified=len(cases), rejected=0):
                raise ValueError("existing zlib behavior must remain equivalent", arm, variant, checks)
            if independent != dict(passed=len(cases) + sum(case[3] == 0 for case in cases), failed=0):
                raise ValueError("the linked image must pass every compatible client case", arm, variant, independent)
            rows[variant] = dict(
                observed_return_from=observed, other_return_from=witness, accepted=observed == rule["import"],
                old_checks=checks, independent_client=independent, build_seconds=round(build_seconds, 6),
                return_check_seconds=round(verified_seconds, 6), sha256=sha256(image.read_bytes()).hexdigest(),
            )
        reports[arm] = rows
    return reports
