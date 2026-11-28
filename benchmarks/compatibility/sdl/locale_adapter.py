"""Calibrate generated ABI adaptation on the SDL locale contract history."""

from argparse import ArgumentParser
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from benchmarks.compatibility.sdl.lifetime_history import SDL, run, signatures

NAME = "SDL_GetPreferredLocales"
LEGACY = "dd1e1e8134f87922e28922d85e6aef5fcf301e9b"
OWNED = "eb998ef6bab2e1716fafd6831c08288c19e4dbbb"
VERSIONS = {
    "owned_records": ("9be73ed7c5d81f5bf5431285ab9a319836adac00", "packed_records"),
    "event_borrow": ("4f8c34840257aa83bf37cb19977376c744b0063e", "event_pool"),
    "thread_borrow": (SDL["manual_temporary"], "thread_pool"),
    "owned_pointers": ("538adc52d2503e7171165492565c81a04b858e2c", "owned_pointer_array"),
}
HEADER = "SDL_locale.h"
CALLER = Path(__file__).with_name("locale_caller.c")


def unpack_headers(repo, revision, prefix):
    prefix.mkdir()
    run("tar", "-xf", "-", "-C", prefix, data=run("git", "archive", revision, "include", cwd=repo))
    return prefix / "include"


def record_fields(headers, header):
    dump = run(
        "clang", "-std=c17", "-I", headers, "-x", "c", "-fsyntax-only",
        "-Xclang", "-ast-dump=json", "-Xclang", "-ast-dump-filter", "-Xclang", "SDL_Locale", "-",
        data=f"#include <{header}>\n".encode(),
    ).decode()
    decoder = json.JSONDecoder()
    fields = []
    while dump.strip():
        node, end = decoder.raw_decode(dump.lstrip())
        dump = dump.lstrip()[end:]
        if node["kind"] == "RecordDecl" and node.get("name") == "SDL_Locale" and node.get("completeDefinition"):
            fields.append(tuple((field["name"], field["type"]["qualType"]) for field in node["inner"]
                                if field["kind"] == "FieldDecl"))
    if len(fields) != 1:
        raise ValueError(("expected one complete SDL_Locale declaration", fields))
    return fields[0]


def plan(prototype, source_fields, required_fields, owner):
    if source_fields != required_fields or {ty for _, ty in required_fields} != {"const char *"}:
        raise ValueError("this calibration covers an identical record of C strings")
    if prototype == "SDL_Locale *(void)" and owner == "packed_records":
        return {"strategy": "forward", "release_source": False}
    if prototype == "const SDL_Locale *const *(int *)" and owner in ("event_pool", "thread_pool"):
        return {"strategy": "pack", "release_source": False}
    if prototype == "SDL_Locale **(int *)" and owner == "owned_pointer_array":
        return {"strategy": "pack", "release_source": True}
    raise ValueError(("unresolved source shape or owner", prototype, owner))


def generate_adapter(prototype, fields, selected):
    prefix = """
#include <SDL3/SDL_locale.h>
#include <stdint.h>
#include <string.h>
#include "locale_fixture.h"

#ifdef __cplusplus
extern "C" {
#endif
SDL_Locale *legacy_locales(void);
#ifdef __cplusplus
}
#endif
"""
    if selected["strategy"] == "forward":
        return prefix + "SDL_Locale *legacy_locales(void) { return SDL_GetPreferredLocales(); }\n"
    pointer = prototype.split("(", 1)[0]
    count_strings = "\n".join(
        f"        if (!count_c_string(items[row]->{name}, &total)) return NULL;" for name, _ in fields
    )
    copy_strings = "\n".join(
        f"        result[row].{name} = copy_c_string(items[row]->{name}, &tail);" for name, _ in fields
    )
    release = "    if (items) probe_free((void *)items);" if selected["release_source"] else ""
    return prefix + f"""
static int count_c_string(const char *value, size_t *total) {{
    if (value) {{
        size_t length = strlen(value) + 1;
        if (length > SIZE_MAX - *total) return 0;
        *total += length;
    }}
    return 1;
}}

static const char *copy_c_string(const char *value, char **tail) {{
    if (!value) return NULL;
    size_t length = strlen(value) + 1;
    char *copy = *tail;
    memcpy(copy, value, length);
    *tail += length;
    return copy;
}}

static SDL_Locale *pack({pointer} items, int count) {{
    if (!items || count < 0 || (size_t)count >= SIZE_MAX / sizeof(SDL_Locale)) return NULL;
    size_t total = ((size_t)count + 1) * sizeof(SDL_Locale);
    for (int row = 0; row < count; ++row) {{
        if (!items[row] || !items[row]->language) return NULL;
{count_strings}
    }}
    SDL_Locale *result = (SDL_Locale *)probe_calloc(1, total);
    if (!result) return NULL;
    char *tail = (char *)(result + (size_t)count + 1);
    for (int row = 0; row < count; ++row) {{
{copy_strings}
    }}
    result[count].language = NULL;
    result[count].country = NULL;
    return result;
}}

SDL_Locale *legacy_locales(void) {{
    int count = 0;
    {pointer} items = SDL_GetPreferredLocales(&count);
    SDL_Locale *result = pack(items, count);
{release}
    return result;
}}
"""


def generate_rust_adapter(prototype, fields, selected):
    members = "\n".join(f"    {name}: *const c_char," for name, _ in fields)
    prefix = f"""
#![no_std]
use core::ffi::c_char;

#[repr(C)]
pub struct Locale {{
{members}
}}

unsafe extern "C" {{ fn abort() -> !; }}

#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {{
    unsafe {{ abort() }}
}}
"""
    if selected["strategy"] == "forward":
        return prefix + """
unsafe extern "C" { fn SDL_GetPreferredLocales() -> *mut Locale; }

#[unsafe(no_mangle)]
pub extern "C" fn legacy_locales() -> *mut Locale {
    unsafe { SDL_GetPreferredLocales() }
}
"""
    result_type = "*const *const Locale" if prototype.startswith("const SDL_Locale") else "*mut *mut Locale"
    count_strings = "\n".join(
        f"        total = total.checked_add(c_string_length(item.{name}))?;" for name, _ in fields
    )
    copy_strings = "\n".join(
        f"            {name}: copy_c_string(item.{name}, &mut tail)," for name, _ in fields
    )
    ending = "\n".join(f"            {name}: ptr::null()," for name, _ in fields)
    release = "        if !items.is_null() { probe_free(items.cast()); }" if selected["release_source"] else ""
    free_declaration = "    fn probe_free(source: *mut c_void);" if release else ""
    return prefix + f"""
use core::ffi::{{c_int, c_void, CStr}};
use core::mem::size_of;
use core::ptr;

unsafe extern "C" {{
    fn SDL_GetPreferredLocales(count: *mut c_int) -> {result_type};
    fn probe_calloc(count: usize, size: usize) -> *mut c_void;
{free_declaration}
}}

fn c_string_length(value: *const c_char) -> usize {{
    if value.is_null() {{ return 0; }}
    unsafe {{ CStr::from_ptr(value) }}.to_bytes_with_nul().len()
}}

fn copy_c_string(value: *const c_char, tail: &mut *mut c_char) -> *const c_char {{
    if value.is_null() {{ return ptr::null(); }}
    let length = c_string_length(value);
    let out = *tail;
    unsafe {{
        ptr::copy_nonoverlapping(value, out, length);
        *tail = out.add(length);
    }}
    out
}}

fn caller_storage(items: *const *const Locale, count: c_int) -> Option<*mut Locale> {{
    if items.is_null() || count < 0 {{ return None; }}
    let count = count as usize;
    let mut total = count.checked_add(1)?.checked_mul(size_of::<Locale>())?;
    for row in 0..count {{
        let item = unsafe {{ (*items.add(row)).as_ref()? }};
        if item.language.is_null() {{ return None; }}
{count_strings}
    }}
    let result: *mut Locale = unsafe {{ probe_calloc(1, total) }}.cast();
    if result.is_null() {{ return None; }}
    let mut tail = unsafe {{ result.add(count + 1) }}.cast();
    for row in 0..count {{
        let item = unsafe {{ &**items.add(row) }};
        unsafe {{ result.add(row).write(Locale {{
{copy_strings}
        }}); }}
    }}
    unsafe {{ result.add(count).write(Locale {{
{ending}
    }}); }}
    Some(result)
}}

#[unsafe(no_mangle)]
pub extern "C" fn legacy_locales() -> *mut Locale {{
    unsafe {{
        let mut count = 0;
        let items = SDL_GetPreferredLocales(&mut count);
        let result = caller_storage(items.cast(), count).unwrap_or(ptr::null_mut());
{release}
        result
    }}
}}
"""


def historical_adapter(repo, revision):
    source = run("git", "show", f"{revision}:src/sdl2_compat.c", cwd=repo).decode()
    match = re.search(r"^SDL_DECLSPEC SDL_Locale \*SDL_GetPreferredLocales\(void\)\n\{.*?^}",
                      source, re.M | re.S)
    if match is None:
        raise ValueError(("missing historical adapter", revision))
    definition = match[0].replace("SDL_DECLSPEC SDL_Locale *SDL_GetPreferredLocales",
                                  "SDL_Locale *legacy_locales", 1)
    return """
#include <SDL3/SDL_locale.h>
#include <string.h>
#include "locale_fixture.h"
#define SDL3_GetPreferredLocales SDL_GetPreferredLocales
#define SDL3_strlen strlen
#define SDL3_calloc probe_calloc
#define SDL3_strlcpy probe_strlcpy
#define SDL_free probe_free
#define SDL3_copyp(destination, source) (*(destination) = *(source))
""" + definition + "\n"


def verify(work, legacy_headers, source_headers, adapter, prototype, ownership, *, language="c"):
    path = work / ("adapter.rs" if language == "rust" else "adapter.c")
    path.write_text(adapter)
    source_dir = CALLER.parent
    flags = ["clang", "-std=c17", "-Wall", "-Wextra", "-Werror", "-I", source_dir]
    provider_flags = []
    if prototype == "SDL_Locale *(void)":
        provider_flags.append("-DPROVIDER_INLINE")
    if ownership in ("packed_records", "owned_pointer_array"):
        provider_flags.append("-DPROVIDER_OWNED")
    if prototype.startswith("const SDL_Locale"):
        provider_flags.append("-DPROVIDER_CONST")
    adapter_object = work / "adapter.o"
    if language == "rust":
        run("rustc", "--edition=2024", "--crate-type=staticlib", "--emit=obj", "-O", "-Dwarnings",
            "-C", "panic=abort",
            path, "-o", adapter_object)
    else:
        adapter_flags = ["clang++", "-std=c++20", "-x", "c++", *flags[2:]] if language == "cpp" else flags
        run(*adapter_flags, "-I", source_headers, "-c", path, "-o", adapter_object)
    run(*flags, *provider_flags, "-I", source_headers, "-c", source_dir / "locale_provider.c",
        "-o", work / "provider.o")
    run(*flags, *provider_flags, "-I", legacy_headers / "SDL2", "-c", CALLER, "-o", work / "caller.o")
    binary = work / "locale_probe"
    run("clang", adapter_object, work / "provider.o", work / "caller.o", "-o", binary)
    return json.loads(run(binary))


def observe(sdl, compatibility, work):
    legacy_headers = unpack_headers(compatibility, LEGACY, work / "legacy")
    expected_fields = record_fields(legacy_headers, "SDL2/SDL_locale.h")
    results = {}
    for stage, (revision, owner) in VERSIONS.items():
        directory = work / stage
        headers = unpack_headers(sdl, revision, directory)
        prototype = signatures(headers, {NAME: HEADER})[NAME]
        fields = record_fields(headers, f"SDL3/{HEADER}")
        selected = plan(prototype, fields, expected_fields, owner)
        adapter = generate_adapter(prototype, fields, selected)
        observations = {
            "c": verify(directory, legacy_headers, headers, adapter, prototype, owner),
            "cpp": verify(directory, legacy_headers, headers, adapter, prototype, owner, language="cpp"),
            "rust": verify(
                directory, legacy_headers, headers, generate_rust_adapter(prototype, fields, selected),
                prototype, owner, language="rust",
            ),
        }
        shared = observations["c"]
        if shared != observations["cpp"] or shared != observations["rust"]:
            raise ValueError(("native adapters disagree", stage, observations))
        if not all(case["accepted"] for case in shared.values()):
            raise ValueError(("legacy caller rejected generated output", stage, shared))
        result = results[stage] = {
            "revision": revision, "source_type": prototype, "source_ownership": owner,
            "plan": selected, "matched_languages": list(observations), "cases": shared,
        }
        if stage == "owned_records":
            continue
        corrected = OWNED if stage == "owned_pointers" else LEGACY
        historical = verify(directory, legacy_headers, headers, historical_adapter(compatibility, corrected),
                            prototype, owner)
        if historical != shared:
            raise ValueError(("corrected historical adapter differs", stage, historical))
        result["matched_historical_adapter"] = corrected
        if stage == "event_borrow":
            shallow = historical_adapter(compatibility, f"{LEGACY}^")
            tests = verify(directory, legacy_headers, headers, shallow, prototype, owner)
            result["before_correction_rejected"] = [case for case, observed in tests.items()
                                                    if not observed["accepted"]]
    return {"clang": run("clang", "--version").decode().splitlines()[0],
            "rustc": run("rustc", "--version").decode().strip(),
            "legacy_fields": expected_fields, "historical_revisions": {"borrow": LEGACY, "owned": OWNED},
            "stages": results}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("sdl_checkout", type=Path)
    parser.add_argument("compatibility_checkout", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sdl-locale-") as name:
        measured = observe(args.sdl_checkout.resolve(), args.compatibility_checkout.resolve(), Path(name))
    print(json.dumps(measured, indent=2))


if __name__ == "__main__":
    main()
