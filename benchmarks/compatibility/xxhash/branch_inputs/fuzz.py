"""Coverage/value-guided Clang control on the same typed XXH32 boundary."""
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from .clang import HEADER, source
from .spg import CASES, LIMIT
from benchmarks.compatibility.xxhash.xxhash_contracts import PROBES

CLANG = "clang-19"
CXX = "clang++-19"
RUNS = 6000
RANDOM_SEEDS = (1, 17, 97, 191, 307)
HARNESS = r'''
#include <array>
#include <cstdio>
#include <cstdlib>

extern "C" uint32_t candidate(const void*, size_t, uint32_t);
extern "C" uint32_t approved_XXH32(const void*, size_t, uint32_t);

static uint32_t decode(const uint8_t *input) {
    return uint32_t(input[0]) | uint32_t(input[1]) << 8
        | uint32_t(input[2]) << 16 | uint32_t(input[3]) << 24;
}
extern "C" int LLVMFuzzerTestOneInput(const uint8_t *input, size_t size) {
    if (size != 8) { return 0; }
    static const auto data = [] {
        std::array<uint8_t, MAX_LENGTH> bytes{};
        for (size_t i = 0; i < bytes.size(); ++i) {
            bytes[i] = uint8_t(131 * i + i / 251);
        }
        return bytes;
    }();
    const auto length = decode(input) % (MAX_LENGTH + 1);
    const auto seed = decode(input + 4);
    const auto observed = candidate(data.data(), length, seed);
    const auto expected = approved_XXH32(data.data(), length, seed);
    if (observed != expected) {
        std::fprintf(stderr, "MISMATCH %u %u %u %u\n", length, seed, expected, observed);
        std::abort();
    }
    return 0;
}
'''.replace("MAX_LENGTH", str(LIMIT))


def trials(root, upstream):
    approved = root / "upstream.o"
    subprocess.run([CLANG, "-O2", "-DXXH_NAMESPACE=approved_", "-c", upstream, "-o", approved],
                   check=True, timeout=30)
    harness = root / "harness.cpp"
    harness.write_text(HEADER + HARNESS)
    base_corpus = root / "original"
    base_corpus.mkdir()
    for number, (length, _, seed) in enumerate(PROBES):
        (base_corpus / str(number)).write_bytes(struct.pack("<II", length, seed))

    results = []
    for case in CASES:
        name = case[0]
        cpp = root / (name + ".cpp")
        cpp.write_text(HEADER + source(case, False))
        image = root / name
        subprocess.run([CXX, "-std=c++20", "-O2", "-fsanitize=fuzzer", cpp, harness, approved, "-o", image],
                       check=True, timeout=30)
        rounds = []
        for seed in RANDOM_SEEDS:
            corpus = root / "corpus"
            shutil.copytree(base_corpus, corpus)
            generated = root / "failure"
            started = perf_counter_ns()
            result = subprocess.run([image, f"-runs={RUNS}", f"-seed={seed}", "-max_len=8",
                "-use_value_profile=1", "-print_final_stats=1", f"-exact_artifact_path={generated}",
                corpus], check=False, capture_output=True, text=True, timeout=90)
            elapsed = perf_counter_ns() - started
            mismatch = re.search(r"MISMATCH (\d+) (\d+) (\d+) (\d+)", result.stderr)
            count = re.search(r"stat::number_of_executed_units:\s+(\d+)", result.stderr)
            if not count or (not mismatch and result.returncode != 0):
                raise RuntimeError(result.stderr)
            row = dict(seed=seed, runs=int(count[1]), elapsed_ns=elapsed)
            if mismatch:
                n, seed_value, expected, observed = map(int, mismatch.groups())
                assert generated.exists() and expected != observed
                row["mismatch"] = dict(length=n, seed=seed_value, expected=expected, observed=observed)
                generated.unlink()
            rounds.append(row)
            shutil.rmtree(corpus)
        results.append(dict(name=name, trials=rounds))
        print(name, sum("mismatch" in row for row in rounds), "/", len(rounds), file=sys.stderr, flush=True)
    return results


if __name__ == "__main__":
    with TemporaryDirectory(prefix="mizume-xxh-fuzzer-") as tmp:
        results = trials(Path(tmp), Path(sys.argv[1]).resolve())
    print(json.dumps(dict(runs=RUNS, results=results), indent=2))
