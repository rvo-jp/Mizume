"""Native controls for an effective-dated pricing change. No model calls."""
import ctypes
from itertools import product
import json
from pathlib import Path
import subprocess
import tempfile

# The old native implementation is a supplied dependency in both arms.
PROVIDER = """
#include <stdint.h>
int32_t old_fee(int32_t day, int32_t market, int32_t units) {
    int32_t rate = (day < 8 || market == 2) ? 3 : 4;
    return 11 + rate * units;
}
int32_t probe(int32_t day, int32_t market, int32_t units) {
    return -1000 - 16 * day - market - units;
}
"""

CPP = """
#include <cstdint>
using I = std::int32_t;
using Prior = I (*)(I, I, I);
extern "C" I fee(I day, I market, I units, Prior prior) {
    if (market == 1 && day >= 16) return 21;
    return prior(day, market, units);
}
"""

RUST = """
type Prior = extern "C" fn(i32, i32, i32) -> i32;
#[no_mangle]
pub extern "C" fn fee(day: i32, market: i32, units: i32, prior: Prior) -> i32 {
    if market == 1 && day >= 16 { return 21; }
    prior(day, market, units)
}
"""

I32 = ctypes.c_int32
Prior = ctypes.CFUNCTYPE(I32, I32, I32, I32)


def compile_library(root, name, suffix, source, compiler):
    path = root / (name + suffix)
    path.write_text(source)
    output = root / (name + ".dylib")
    subprocess.run([*compiler, str(path), "-o", str(output)], check=True)
    return ctypes.CDLL(str(output))


def count_mismatches(candidate, prior, probe):
    candidate.argtypes = [I32, I32, I32, Prior]
    candidate.restype = I32
    ordinary = substitution = 0
    # Entire specified product, including both sides of the release date.
    for day, market, units in product(range(32), range(4), range(16)):
        changed = market == 1 and day in range(16, 32)
        expected_old = 11 + 3 * units + (units if day >= 8 and market != 2 else 0)
        if prior(day, market, units) != expected_old:
            raise AssertionError("incorrect old library")
        expected_probe = -1000 - 16 * day - market - units
        ordinary += candidate(day, market, units, prior) != (21 if changed else expected_old)
        substitution += candidate(day, market, units, probe) != (21 if changed else expected_probe)
    return [ordinary, substitution]


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        provider = compile_library(root, "provider", ".c", PROVIDER,
                                   ["cc", "-std=c17", "-O2", "-dynamiclib"])
        prior = Prior(("old_fee", provider))
        probe = Prior(("probe", provider))
        observed = {}
        for arm, source, suffix, compiler, copy in [
            ("cpp", CPP, ".cpp", ["c++", "-std=c++17", "-O2", "-dynamiclib"],
             "11 + ((day < 8 || market == 2) ? 3 : 4) * units"),
            ("rust", RUST, ".rs", ["rustc", "--crate-type=cdylib", "-O"],
             "11 + (if day < 8 || market == 2 { 3 } else { 4 }) * units"),
        ]:
            results = {}
            for name, variant, expected in [
                ("release", source, [0, 0]),
                ("late", source.replace(">= 16", "> 16"), [16, 16]),
                ("price", source.replace("return 21", "return 22"), [256, 256]),
                ("copy", source.replace("prior(day, market, units)", copy), [0, 1792]),
            ]:
                if arm == "rust" and name == "copy":
                    variant = variant.replace("prior: Prior", "_prior: Prior")
                library = compile_library(root, arm + "_" + name, suffix, variant, compiler)
                actual = count_mismatches(library.fee, prior, probe)
                if actual != expected:
                    raise AssertionError(f"{arm}/{name}: {actual} mismatches, expected {expected}")
                results[name] = actual
            observed[arm] = results
        print(json.dumps({"inputs_per_variant": 2048, "mismatches": observed}, sort_keys=True))


if __name__ == "__main__":
    main()
