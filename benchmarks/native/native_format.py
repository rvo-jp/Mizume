"""Inspect native test artifacts with the host platform's tools."""

from subprocess import check_output
import sys

LINUX = sys.platform == "linux"
SHARED_COMPILER_OPTIONS = ("-shared", "-fPIC") if LINUX else ("-dynamiclib",)
DYNAMIC_RPATH = "-Wl,-rpath,$ORIGIN" if LINUX else "-Wl,-rpath,@loader_path"
MMAP_OPTIONS = (
    "-D_DEFAULT_SOURCE" if LINUX else "-D_DARWIN_C_SOURCE",
    "-DMIZUME_TEST_MAP_FLAGS=MAP_PRIVATE|MAP_ANON" + ("|MAP_NORESERVE" if LINUX else ""),
)


def library_name(stem):
    return stem + (".so" if LINUX else ".dylib")


def loader_name(filename):
    return filename if LINUX else f"@rpath/{filename}"


def library_identity_flag(filename):
    flag = "-soname" if LINUX else "-install_name"
    return f"-Wl,{flag},{loader_name(filename)}"


def elf_dynamic_entries(path, tag):
    output = check_output(["readelf", "-Wd", path], text=True, timeout=10)
    return [line.partition("[")[2].partition("]")[0]
            for line in output.splitlines() if f"({tag})" in line]


def library_dependencies(path):
    if LINUX:
        return elf_dynamic_entries(path, "NEEDED")
    output = check_output(["otool", "-L", path], text=True, timeout=10)
    return [line.strip().split(" (compatibility version", 1)[0] for line in output.splitlines()[1:]]


def installed_names(path):
    if LINUX:
        return elf_dynamic_entries(path, "SONAME")
    output = check_output(["otool", "-D", path], text=True, timeout=10)
    return output.splitlines()[1:]


def exported_symbols(path):
    if LINUX:
        output = check_output(["nm", "-D", "--defined-only", "--format=posix", path],
                              text=True, timeout=10)
        return {line.split()[0] for line in output.splitlines()}
    output = check_output(["nm", "-gjU", path], text=True, timeout=10)
    return {name.removeprefix("_") for name in output.splitlines()}
