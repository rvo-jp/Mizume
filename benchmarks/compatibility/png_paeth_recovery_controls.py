"""Use Git and native exhaustive checking to select Paeth repairs in C++ and Rust."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from platform import machine, system
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.png_paeth_candidates import CONTROL
from benchmarks.compatibility.png_paeth_selection import SAVED, VALUES, c_export, decode_predictor, reference
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.recovery.history_recovery_trials import git


CPP = """#include <cstdint>
#include <cstdlib>

extern "C" int32_t paeth(int32_t left, int32_t above, int32_t diagonal) {
    left &= 255;
    above &= 255;
    diagonal &= 255;
    const int gradient = left + above - diagonal;
    const int a = std::abs(above - diagonal);
    const int b = std::abs(left - diagonal);
    const int c = std::abs(gradient - diagonal);
    int result = diagonal;
    if (b < c || b == c) result = above;
    if (a <= b && a <= c) result = left;
    return result;
}
"""

RUST = """#[unsafe(no_mangle)]
pub extern "C" fn paeth(left: i32, above: i32, diagonal: i32) -> i32 {
    let (left, above, diagonal) = (left & 255, above & 255, diagonal & 255);
    let gradient = left + above - diagonal;
    let a = (above - diagonal).abs();
    let b = (left - diagonal).abs();
    let c = (gradient - diagonal).abs();
    let mut result = diagonal;
    if b < c || b == c { result = above; }
    if a <= b && a <= c { result = left; }
    result
}
"""

EXHAUSTIVE = """
unsigned count_mismatches(int (*actual)(int, int, int)) {
    unsigned failed = 0;
    for (int left = 0; left < 256; ++left) {
        for (int above = 0; above < 256; ++above) {
            for (int diagonal = 0; diagonal < 256; ++diagonal) {
                failed += actual(left, above, diagonal) != candidate(left, above, diagonal, 0);
            }
        }
    }
    return failed;
}
"""


def full_domain(root):
    source = root / "verify.c"
    source.write_text(CONTROL + EXHAUSTIVE)
    library = root / library_name("verify")
    run(["clang", "-std=c17", "-O2", *SHARED_COMPILER_OPTIONS, source, "-o", library], check=True,
        capture_output=True, timeout=20)
    compare = ctypes.CDLL(str(library)).count_mismatches
    predictor = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32)
    compare.argtypes = [predictor]
    compare.restype = ctypes.c_uint32
    return lambda function: compare(ctypes.cast(function, predictor))


def build(source, name, options):
    library = source.with_name(library_name(name))
    run([*options, source, "-o", library], check=True, capture_output=True, timeout=30)
    return c_export(library)


def reverse_hunks(source, approved):
    patch = git(source.parent, "diff", "--no-ext-diff", "--no-color", "--unified=0", approved, "--", source.name)
    header, *hunks = patch.split(b"\n@@ ")
    if len(hunks) != 2:
        raise ValueError("the control must present two independently reversible Git hunks")
    return [header + b"\n@@ " + hunk.rstrip(b"\n") + b"\n" for hunk in hunks]


def add_consumer_program(program, arm, clients):
    functions = []
    for offset in range(clients):
        name = f"paeth_client_{offset:03d}"
        if arm == "cpp":
            functions.append(f'extern "C" int32_t {name}(int32_t a, int32_t b, int32_t c) '
                             f'{{ return paeth(a, b, c) + {offset}; }}\n')
        else:
            functions.append(f'#[unsafe(no_mangle)]\npub extern "C" fn {name}(a: i32, b: i32, c: i32) -> i32 '
                             f'{{ paeth(a, b, c) + {offset} }}\n')
    return program + "".join(functions)


def check_consumers(library, count, expected):
    failures = set()
    for offset in range(count):
        predictor = c_export(library, f"paeth_client_{offset:03d}")
        if any(predictor(*case) != expected[case] + offset for case in (*SAVED, (0, 3, 1))):
            failures.add(offset)
    return failures


def observe(root, arm, ext, program, options, expected, retained, domain, clients):
    root.mkdir()
    source = root / ("predictor" + ext)
    program = add_consumer_program(program, arm, clients)
    source.write_text(program)
    git(root, "init", "--quiet")
    approved = checkpoint(source, "Approve the Paeth tie rule")
    baseline = build(source, "baseline", options)
    if domain(baseline) or any(baseline(*inputs) != output for inputs, output in (expected | retained).items()):
        raise ValueError((arm, "the initial program must agree with both independent controls"))
    independent = program.replace("left + above", "above + left")
    broken = independent.replace("b == c", "b < c")
    source.write_text(broken)
    current = build(source, "broken", options)
    exposed = domain(current)
    if exposed == 0 or any(current(*case) != retained[case] for case in SAVED):
        raise ValueError((arm, "the saved cases should pass on the broken program"))
    candidates = []
    selected = []
    start = monotonic()
    for index, patch in enumerate(reverse_hunks(source, approved)):
        source.write_text(broken)
        run(["git", "apply", "--reverse", "--unidiff-zero", "-"], cwd=root,
            input=patch, check=True, capture_output=True, timeout=20)
        candidate = build(source, f"candidate-{index}", options)
        mismatches = domain(candidate)
        candidates.append(dict(hunk=index, patch_bytes=len(patch), exhaustive_mismatches=mismatches))
        if mismatches == 0:
            library = source.with_name(library_name(f"candidate-{index}"))
            if not check_consumers(library, clients, retained):
                selected.append((source.read_text(), candidate))
    seconds = monotonic() - start
    if len(selected) != 1 or selected[0][0] != independent:
        raise ValueError((arm, "the unique correct repair must preserve the independent edit", candidates))
    restored_source, restored = selected[0]
    if any(restored(*inputs) != output for inputs, output in (expected | retained).items()):
        raise ValueError((arm, "the repair did not match independent libpng observations"))
    dependent_tests = {}
    if clients:
        previous = check_consumers(source.with_name(library_name("broken")), clients, retained)
        if previous != set(range(clients)):
            raise ValueError((arm, "each dependent client should observe the seeded regression", previous))
        source.write_text(restored_source.replace(f"paeth(a, b, c) + {clients - 1}", f"paeth(a, b, c) + {clients}"))
        qualified = build(source, "wrong-client", options)
        wrong_client = check_consumers(source.with_name(library_name("wrong-client")), clients, retained)
        if domain(qualified) or wrong_client != {clients - 1}:
            raise ValueError((arm, "the downstream acceptance gate must catch the extra fault", wrong_client))
        dependent_tests = dict(clients=dict(public_count=clients, observations=clients * (len(SAVED) + 1),
                                           wrong_at_tie=len(previous), rejected_independent_fault=clients - 1))
    source.write_text(restored_source)
    compiler = run([options[0], "--version"], check=True, capture_output=True, text=True, timeout=20)
    return dict(compiler=compiler.stdout.splitlines()[0], approved_commit=approved,
                candidates=candidates, faulty_mismatches=exposed,
                external_observations=len(expected), retained_inputs=len(SAVED),
                restored_retained_example_results=[retained[case] for case in SAVED],
                restored_sha256=sha256(restored_source.encode()).hexdigest(),
                search_build_and_check_seconds=round(seconds, 6), **dependent_tests)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=0, choices=range(201), metavar="0..200")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-png-source-recovery-") as temporary:
        root = Path(temporary)
        decoder, libpng = reference(root)
        expected = {inputs: decode_predictor(decoder, *inputs) for inputs in product(VALUES, repeat=3)}
        retained = {case: decode_predictor(decoder, *case) for case in (*SAVED, (0, 3, 1))}
        domain = full_domain(root)
        rows = {
            "cpp": observe(root / "cpp", "cpp", ".cpp", CPP,
                           ["clang++", "-std=c++17", "-O2", *SHARED_COMPILER_OPTIONS], expected, retained, domain, args.clients),
            "rust": observe(root / "rust", "rust", ".rs", RUST,
                            ["rustc", "--edition=2024", "--crate-type", "cdylib", "-O"], expected, retained, domain, args.clients),
        }
    print(json.dumps(dict(rows=rows, platform=f"{system()} {machine()}",
                          libpng=libpng, exhaustive_inputs=256**3,
                          git=git(Path.cwd(), "--version").decode().strip()), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
