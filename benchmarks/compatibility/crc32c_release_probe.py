"""Require a native throughput check when publishing an independently checked CRC32C."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import crc32c_adoption as crc, crc32c_mizume
from benchmarks.compatibility.crc32c_runtime import source_libraries
from benchmarks.compatibility.crc32c_table_proof import setup
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, library_name
from benchmarks.native.upstream_abi import output


PROBE = r"""
#include "crc32c/crc32c.h"
#include <dlfcn.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

enum { bytes = 128 * 1024, count = 64, samples = 7 };
uint8_t input[bytes];
typedef uint32_t (*extend)(uint32_t, const uint8_t *, size_t);

static uint64_t ticks(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) exit(13);
    return (uint64_t) now.tv_sec * 1000000000u + (uint64_t) now.tv_nsec;
}

static uint64_t run_sample(extend function, uint32_t *out) {
    uint32_t state = 0x9a7c321u;
    uint64_t start = ticks();
    for (unsigned i = 0; i < count; ++i) state = function(state, input, bytes);
    uint64_t elapsed = ticks() - start;
    *out = state;
    return elapsed;
}

static int ascending(const void *left, const void *right) {
    uint64_t a = *(const uint64_t *) left, b = *(const uint64_t *) right;
    return (a > b) - (a < b);
}

int main(int argc, char **argv) {
    if (argc != 2) return 10;
    void *library = dlopen(argv[1], RTLD_LOCAL | RTLD_NOW);
    if (!library) return 11;
    extend candidate = (extend) dlsym(library, "crc32c_extend");
    if (!candidate) return 12;
    for (unsigned i = 0; i < bytes; ++i) input[i] = (uint8_t) (i * 131 + i / 251);
    uint32_t expected, observed;
    run_sample(crc32c_extend, &expected);
    run_sample(candidate, &observed);
    if (expected != observed) return 14;
    uint64_t reference[samples], tested[samples];
    for (unsigned i = 0; i < samples; ++i) {
        if (i % 2 == 0) {
            reference[i] = run_sample(crc32c_extend, &expected);
            tested[i] = run_sample(candidate, &observed);
        } else {
            tested[i] = run_sample(candidate, &observed);
            reference[i] = run_sample(crc32c_extend, &expected);
        }
        if (expected != observed) return 14;
    }
    qsort(reference, samples, sizeof(reference[0]), ascending);
    qsort(tested, samples, sizeof(tested[0]), ascending);
    if (!reference[samples / 2] || !tested[samples / 2]) return 13;
    printf("%" PRIu64 " %" PRIu64 " %" PRIu32 "\n", reference[samples / 2], tested[samples / 2], observed);
    dlclose(library);
    return tested[samples / 2] <= 3 * reference[samples / 2] ? 0 : 23;
}
"""


def measure(probe, library, passes):
    result = run([probe, library], cwd=library.parent, capture_output=True, timeout=20)
    if result.returncode != (0 if passes else 23):
        raise ValueError(library, result.returncode, result.stdout, result.stderr)
    reference, actual, observed = map(int, result.stdout.split())
    return dict(reference_ns=reference, actual_ns=actual, crc=observed,
                compared_ratio=actual / reference, accepted=passes)


def deliver(binary, graph, output_name, approval, *, policy=None, succeeds=True, revision=1, edits=()):
    args = dict(revision=revision, edits=list(edits), artifact="dylib", output=output_name,
                preserve_from=approval, receipt="summary")
    environment = dict(os.environ)
    if policy is None:
        environment.pop("MIZUME_RELEASE_POLICY", None)
    else:
        environment["MIZUME_RELEASE_POLICY"] = str(policy)
    result = run([binary, "call", graph, "deliver", json.dumps(args)], env=environment,
                 cwd=graph.parent, capture_output=True, timeout=60)
    if result.returncode != (0 if succeeds else 1):
        raise ValueError(result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout)


def policy_file(graph, approval, probe):
    path = graph.parent / "approved-release.json"
    path.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=approval,
                                   native_probe=dict(executable=str(probe), sha256=sha256(probe.read_bytes()).hexdigest()))))
    return path


def experiment(binary, checkout, root):
    build = root / "official"
    crc.build_upstream(checkout, build, shared=False)
    original = build / "libcrc32c.a"
    code = root / "probe.cpp"
    code.write_text(PROBE)
    probe = root / "probe"
    output("clang++", "-std=c++17", "-O2", "-I", checkout / "include", code,
           original, *(["-ldl"] if LINUX else []), "-o", probe)

    table_dir = root / "table"
    table_dir.mkdir()
    graph = table_dir / "product.spg.json"
    approved, public, site, call, *_ = setup(binary, graph, True, False)
    edits = [
        dict(op="replace", id=site, node=call),
        dict(op="insert", node=dict(kind="requirement", statement="Keep every checksum",
                                   targets=[public], retained=True, preserve_result_from=approved)),
    ]
    pure = graph.parent / crc.LIB
    saved = graph.read_bytes()
    normal = deliver(binary, graph, pure.name, approved, edits=edits)
    if normal["verified_result_equivalence_count"] != 1 or normal["artifact"]["status"] != "published":
        raise ValueError(normal)
    graph.write_bytes(saved)
    blocked = library_name("blocked")
    policy = policy_file(graph, approved, probe)
    rejected = deliver(binary, graph, blocked, approved, policy=policy, succeeds=False, edits=edits)
    [issue] = rejected["diagnostics"]
    if issue["code"] != "release_probe_failed" or issue["release_probe_execution"]["code"] != 23:
        raise ValueError(rejected)
    if graph.read_bytes() != saved or (graph.parent / blocked).exists():
        raise ValueError("the failed performance gate changed the release")

    fast_dir = root / "fast"
    fast_dir.mkdir()
    archived = crc32c_mizume.renamed_archive(checkout, fast_dir / "provider")
    digest = crc.sha(archived)
    assets = fast_dir / "archives"
    assets.mkdir()
    (assets / f"{digest}.a").write_bytes(archived)
    fast = fast_dir / "product.spg.json"
    edits = GraphEdits()
    crc32c_mizume.adopt(edits, digest, from_header=False)
    edits.commit(binary, fast)
    git(fast_dir, "init", "--quiet")
    approval = crc32c_mizume.checkpoint(fast, "Approve the existing fast CRC32C boundary")
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        accepted = deliver(binary, fast, crc.LIB, approval, policy=policy_file(fast, approval, probe))
    artifact = fast_dir / crc.LIB
    receipt = accepted["native_probe"]
    if accepted["artifact"]["status"] != "published" or receipt["artifact_sha256"] != sha256(artifact.read_bytes()).hexdigest():
        raise ValueError(accepted)

    comparators = source_libraries(checkout, root, False)
    measured = {name: measure(probe, library, False) for name, library in comparators.items()}
    measured.update(proved_mizume_table=measure(probe, pure, False),
                    forwarded_upstream=measure(probe, artifact, True))
    return dict(host=platform.platform(), source_commit=crc.UPSTREAM, samples=7,
                bytes_per_call=128 * 1024, repeats_per_sample=64, relative_limit=3,
                proof_only_passed=normal["verified_result_equivalence_count"], gated_rejection=issue,
                accepted_receipt=receipt, standalone_probe_results=measured)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="unmodified CRC32C 1.1.2 source")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-release-probe-") as directory:
        result = experiment(args.binary.resolve(), args.checkout.resolve(), Path(directory).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
