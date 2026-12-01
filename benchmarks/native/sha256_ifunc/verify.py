"""Replay ELF loader dispatch through the shared version of the C SHA contract."""

from argparse import ArgumentParser
from ctypes import CDLL, POINTER, c_int32, c_size_t, c_uint8
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.native.sha256_buffer.routes import WRAPPER
from benchmarks.native.sha256_buffer.verify import accepted, compile_client, digest, file_timings, overlap, publish


def inspect(*args):
    return run(args, capture_output=True, text=True, check=True, timeout=15).stdout


def public_and_needed(path):
    dynamic = inspect("readelf", "--dyn-syms", "--wide", path)
    rows = re.findall(r"^\s*\d+:\s+\w+\s+\d+\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)", dynamic, re.M)
    public = [(kind, name) for kind, binding, visibility, index, name in rows
              if binding in ("GLOBAL", "WEAK", "UNIQUE") and visibility in ("DEFAULT", "PROTECTED") and index != "UND"]
    assert public == [("FUNC", "mizume_sha256_buffer")], dynamic
    entries = inspect("readelf", "-dW", path)
    return re.findall(r"\(NEEDED\).*\[([^\]]+)\]", entries)


def native_calls(module, directory, feature_bit, clang):
    matched = r"(^define internal [^\n]+ @mizume\.sha256\.hw\.\d+\([^\n]+\nentry:\n)"
    module, visits = re.subn(matched, r"\1  %observed = atomicrmw add ptr @probe_counter, i32 1 monotonic\n", module, flags=re.M)
    assert visits == 1 and module.count("and i64 %features, 64") == 1
    module = module.replace("and i64 %features, 64", f"and i64 %features, {feature_bit}")
    module += "\n@probe_counter = internal global i32 0, align 4\n"
    module += "\ndefine i32 @probe_visits() {\n  %n = load atomic i32, ptr @probe_counter monotonic, align 4\n  ret i32 %n\n}\n"
    source = directory / f"observe-{feature_bit}.ll"
    source.write_text(module)
    library = source.with_suffix(".so")
    inspect(clang, "-x", "ir", "-shared", "-fPIC", "-O2", "-Wl,-z,defs", "-Wno-override-module", source, "-o", library)
    loaded = CDLL(str(library), mode=os.RTLD_NOW)
    operation = loaded.mizume_sha256_buffer
    operation.argtypes = [POINTER(c_uint8), c_size_t, POINTER(c_uint8), c_size_t]
    operation.restype = c_int32
    count = loaded.probe_visits
    count.restype = c_int32
    assert count() == 0
    for length in (0, 63, 64, 65, 130):
        payload = bytes(range(length))
        data = (c_uint8 * length).from_buffer_copy(payload) if length else None
        result = (c_uint8 * 33)(*([0xa7] * 33))
        before = count()
        assert operation(data, length, result, len(result)) == 0
        assert bytes(result) == sha256(payload).digest() + b"\xa7"
        assert count() - before == (length // 64 if feature_bit else 0)
    return count()


def observe(out, trace, root, clang):
    relocations = inspect("readelf", "-Wr", out)
    symbols = inspect("readelf", "-Ws", out)
    assert relocations.count("R_AARCH64_IRELATIVE") == 1
    assert "getauxval" not in symbols
    (local,) = re.findall(r"IFUNC\s+LOCAL\s+DEFAULT\s+\d+\s+(mizume\.fn\.\d+)", symbols)
    resolver = local.replace("mizume.fn.", "mizume.sha256.resolve.")
    assembly = inspect("objdump", f"--disassemble={resolver}", out)
    assert f"<{resolver}>:" in assembly
    instructions = re.findall(r"^[ \t]*[0-9a-f]+:[ \t]+[0-9a-f]{8}[ \t]+([a-z.]+)(?:[ \t]+(.*))?$", assembly, re.M)
    assert instructions, assembly
    assert all(name in {"adr", "adrp", "add", "and", "tst", "csel", "mov", "ret", "nop", "bti"}
               and ":got:" not in operands for name, operands in instructions), assembly
    assert instructions[-1][0] == "ret", assembly
    modules = {p.read_text() for p in trace.iterdir()}
    (selected,) = (module for module in modules if f"@{local} = internal ifunc" in module)
    assert "@getauxval" not in selected
    return {
        "local_ifunc": local,
        "loader_relocations": 1,
        "resolver_instructions": [name for name, _ in instructions],
        "hardware_calls_normal": native_calls(selected, root, 64, clang),
        "hardware_calls_masked": native_calls(selected, root, 0, clang),
    }


def verify(compilers, rust, paths, repeats, glibc_library_dir):
    clang = shutil.which("clang")
    assert clang
    with TemporaryDirectory(prefix="mizume-sha-ifunc-") as tmp:
        root = Path(tmp).resolve()
        trace = root / "traces"
        trace.mkdir()
        proxy = root / "clang"
        proxy.write_text(WRAPPER)
        proxy.chmod(0o700)
        checks, libraries = {}, {}
        graphs, headers, objects, archives = set(), set(), set(), set()
        with patch.dict(os.environ):
            os.environ.pop("LD_LIBRARY_PATH", None)
            for name, compiler in compilers.items():
                graph, header, archive = publish(compiler, root/name)
                shared = graph.with_name("libsha.so")
                libraries[name] = shared
                settings = {
                    "MIZUME_EMISSION_OBSERVATIONS": str(trace),
                    "MIZUME_REAL_CLANG": clang,
                    "PATH": str(root) + os.pathsep + os.environ["PATH"],
                } if name == "ifunc" else {}
                with patch.dict(os.environ, settings):
                    review = accepted(compiler, graph, "deliver", dict(revision=1, edits=[], artifact="dylib", output=shared.name))
                assert len(review["verified_requirements"]) == 13
                assert review["artifact"]["status"] == "published"
                checks[name] = {"compiler_sha256": digest(compiler), "shared_sha256": digest(shared),
                                "needed": public_and_needed(shared),
                                "retained_examples": 13}
                graphs.add(digest(graph))
                headers.add(digest(header))
                if name in ("portable", "ifunc"):
                    obj = graph.with_name("plain.o")
                    accepted(compiler, graph, "build", dict(artifact="object", output=obj.name))
                    objects.add(digest(obj))
                    archives.add(digest(archive))
                if name == "ifunc":
                    checks[name].update(observe(shared, trace, root, clang))
            assert len(graphs) == len(headers) == len(objects) == len(archives) == 1
            assert checks["ifunc"]["needed"] == checks["portable"]["needed"]
            (root/"rust").mkdir()
            symbols = root/"rust"/"exports.map"
            symbols.write_text("{ global: mizume_sha256_buffer; local: *; };\n")
            library = root/"rust"/"libsha.so"
            libraries["rust"] = library
            inspect(clang, "-shared", "-Wl,-z,defs", f"-Wl,--version-script={symbols}",
                    f"-Wl,-soname,{library.name}", "-Wl,--whole-archive", rust, "-Wl,--no-whole-archive",
                    "-ldl", "-lpthread", "-lm", "-o", library)
            checks["rust"] = {"archive_sha256": digest(rust), "shared_sha256": digest(library),
                              "needed": public_and_needed(library)}
            consumer = compile_client(root/"linked-consumer", header, libraries["ifunc"],
                                      link_flags=("-Wl,-rpath,$ORIGIN",))
            executables = {}
            for name, library in libraries.items():
                exe = library.parent / consumer.name
                shutil.copy2(consumer, exe)
                executables[name] = exe
                checks[name]["cpp_overlap_cases"] = overlap(exe)
            old_loader = None
            if glibc_library_dir:
                dlopen = root/"dlopen-consumer"
                inspect(clang, "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror",
                        Path(__file__).with_name("load.c"), "-ldl", "-o", dlopen)
                loader = glibc_library_dir / "ld-linux-aarch64.so.1"
                expected = sha256(bytes(range(130))).hexdigest() + "\n"
                for library in (libraries["ifunc"], libraries["portable"]):
                    assert inspect(dlopen, library) == expected
                    assert inspect(loader, "--library-path", glibc_library_dir, dlopen, library) == expected
                old_loader = {"version": inspect(loader, "--version").splitlines()[0],
                              "dlopen_rtld_now_both_outputs_match": True}
            return {
                "spg_sha256": graphs.pop(), "header_sha256": headers.pop(),
                "portable_and_ifunc_archive_sha256": archives.pop(),
                "portable_and_ifunc_object_sha256": objects.pop(),
                "verification": checks, "repeat": repeats, "linked_consumer_sha256": digest(consumer),
                "older_glibc": old_loader,
                "workloads": file_timings(executables, paths, repeats),
            }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for compiler in ("ifunc", "portable", "lazy", "rust"):
        parser.add_argument(f"--{compiler}", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=7)
    parser.add_argument("--glibc-library-dir", type=Path, help="directory with an older AArch64 loader and libc")
    parser.add_argument("workload", type=Path, nargs="+")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("repeat must be positive")
    compilers = {name: getattr(args, name).resolve() for name in ("portable", "lazy", "ifunc")}
    print(json.dumps(verify(compilers, args.rust.resolve(), [p.resolve() for p in args.workload], args.repeat,
                            args.glibc_library_dir), indent=2))
