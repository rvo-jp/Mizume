"""Check whether compiled Rust and C++ retain QOI results after operand changes."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.scalar_compatibility import QOI_COMMIT, native_function, prepare_upstream_index
from benchmarks.compatibility.qoi.qoi_module_controls import RGBA

VARIANTS = ("approved", "reordered", "fault")
COMPILERS = {
    "rust": ("rustc", "--edition=2024", "--crate-type", "cdylib", "-O"),
    "cpp": ("clang++", "-std=c++17", "-O2"),
}


def generate(arm, count, variant):
    left, right = ("rg", "ba") if variant == "approved" else ("ba", "rg")
    if arm == "cpp":
        operator = "-" if variant == "fault" else "+"
        hash_value = "rg - (0u - ba)" if variant == "negated" else f"{left} {operator} {right}"
        lines = [
            "using U = unsigned;",
            "static_assert(sizeof(U) == 4);",
            "static U color_index(U r, U g, U b, U a) {",
            "    const U rg = r * 3u + g * 5u;",
            "    const U ba = b * 7u + a * 11u;",
            f"    const U hash = {hash_value};",
            "    return hash - (hash >> 6) * 64u;",
            "}",
        ]
        lines.extend(
            f'extern "C" U consumer_{i}(U r, U g, U b, U a) {{ return color_index(r,g,b,a) + {i}u; }}'
            for i in range(count)
        )
    else:
        operator = "wrapping_sub" if variant == "fault" else "wrapping_add"
        hash_value = "rg.wrapping_sub(0u32.wrapping_sub(ba))" if variant == "negated" \
            else f"{left}.{operator}({right})"
        lines = [
            "fn color_index(r: u32, g: u32, b: u32, a: u32) -> u32 {",
            "    let rg = r.wrapping_mul(3).wrapping_add(g.wrapping_mul(5));",
            "    let ba = b.wrapping_mul(7).wrapping_add(a.wrapping_mul(11));",
            f"    let hash = {hash_value};",
            "    hash - (hash >> 6) * 64",
            "}",
        ]
        lines.extend(
            f'#[unsafe(no_mangle)]\npub extern "C" fn consumer_{i}(r: u32, g: u32, b: u32, a: u32) -> u32 '
            f'{{ color_index(r,g,b,a).wrapping_add({i}) }}'
            for i in range(count)
        )
    return "\n".join(lines) + "\n"


def compile_variants(root, arm, consumers, oracle, repetitions, variants, representation):
    root.mkdir()
    compiler = COMPILERS[arm]
    is_rust = arm == "rust"
    source = root / ("candidate.rs" if is_rust else "candidate.cpp")
    if representation == "object":
        output_flags = ["--emit=obj"] if is_rust else ["-c"]
        output = root / "candidate.o"
    else:
        output_flags = ["--emit=llvm-ir"] if is_rust else ["-S", "-emit-llvm"]
        output = root / "candidate.ll"
    link_flags = [] if is_rust else ["-dynamiclib"]
    inputs = [generate(arm, consumers, variant) for variant in variants]
    observed = {variant:[] for variant in variants}
    before = None
    digests = {}
    matches_approved = {}
    for repeat in range(repetitions):
        order = tuple(range(len(variants))) if repeat % 2 == 0 else tuple(reversed(range(len(variants))))
        for index in order:
            variant = variants[index]
            source.write_text(inputs[index])
            started = monotonic()
            run([*compiler, *output_flags, source.name, "-o", output.name], cwd=root,
                check=True, capture_output=True, timeout=60)
            compiled = output.read_bytes()
            digest = sha256(compiled).hexdigest()
            observed[variant].append(round(monotonic()-started,6))
            if digest != digests.setdefault(variant,digest):
                raise ValueError((arm, variant, "output differed between repetitions"))
            if repeat == 0 and variant == "approved":
                before = compiled
            if variant == "fault" and compiled == before:
                raise ValueError((arm, variant, "a known fault produced the same output"))
            matches_approved[variant] = compiled == before

    native = {}
    for variant, text in zip(variants, inputs, strict=True):
        library = root / f"{variant}.dylib"
        source.write_text(text)
        run([*compiler,*link_flags,source.name,"-o",library.name],cwd=root,
            check=True,capture_output=True,timeout=60)
        compiled = ctypes.CDLL(str(library))
        mismatches = 0
        for i in range(consumers):
            entry = native_function(compiled,f"consumer_{i}")
            errors = sum(entry(*color) != oracle(*color)+i for color in RGBA)
            if errors != (12 if variant == "fault" else 0):
                raise ValueError((arm, variant, i, errors))
            mismatches += errors
        native[variant] = dict(dylib_sha256=sha256(library.read_bytes()).hexdigest(),
                               cases=consumers*len(RGBA), mismatches=mismatches)
    version = run([compiler[0],"--version"],check=True,capture_output=True,text=True).stdout.splitlines()[0]
    return dict(compiler=version, consumers=consumers, native=native, **{
        f"optimized_{representation}_sha256": digests,
        f"matches_approved_{representation}": matches_approved,
        f"{representation}_compile_seconds": observed,
        f"median_{representation}_compile_seconds": {variant: median(times) for variant, times in observed.items()},
    })


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("qoi", type=Path)
    parser.add_argument("--consumers", type=int, nargs="+", default=[1, 1000])
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--negated", action="store_true", help="use subtraction of a negated addend")
    parser.add_argument("--object", action="store_true", help="compare emitted native object files")
    args = parser.parse_args()
    if min(args.consumers) < 1 or args.repetitions < 1 or len(set(args.consumers)) != len(args.consumers):
        parser.error("choose distinct positive consumer counts and at least one repetition")
    with TemporaryDirectory(prefix="mizume-qoi-llvm-") as temporary:
        root = Path(temporary).resolve()
        oracle, header = prepare_upstream_index(args.qoi.resolve(),root)
        variants = ("approved", "negated", "fault") if args.negated else VARIANTS
        representation = "object" if args.object else "ir"
        rows = [{"arm":arm,**compile_variants(root/f"{arm}-{consumers}", arm, consumers, oracle,
                                             args.repetitions, variants, representation)}
                for consumers in args.consumers for arm in COMPILERS]
        print(json.dumps(dict(qoi=QOI_COMMIT,header_sha256=header,rows=rows),indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
