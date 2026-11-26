"""Use one authorized CRC32C archive and SPG from both macOS architectures."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import crc32c_adoption as crc, crc32c_mizume as mizume
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.upstream_abi import output
from benchmarks.recovery.literal_repair_replay import call


ARCHITECTURES = ("arm64", "x86_64")


def universal_archive(checkout, root):
    slices = {}
    for arch in ARCHITECTURES:
        build = root / f"static-{arch}"
        mizume.renamed_archive(checkout, build, architecture=arch)
        slices[arch] = build / "libcrc32c.a"
    library = root / "provider.a"
    output("lipo", "-create", *slices.values(), "-output", library)
    if set(output("lipo", "-archs", library).split()) != set(ARCHITECTURES):
        raise ValueError("expected both archive architectures")
    return library.read_bytes(), {arch:crc.sha(path.read_bytes()) for arch,path in slices.items()}


def probe(checkout, candidate, root, arch):
    original_build = root / f"original-{arch}"
    crc.build_upstream(checkout, original_build, architecture=arch)
    original = original_build / crc.LIB
    consumer = crc.compile_client(checkout, original, original_build / "consumer", architecture=arch)
    if output("lipo", "-archs", candidate) != arch or output("lipo", "-archs", consumer) != arch:
        raise ValueError("the candidate and C consumer must have the intended architecture")
    cases = list(crc.corpus())
    original_result = crc.observe(consumer, original, cases)
    candidate_result = crc.observe(consumer, candidate, cases)
    if (any(original_result["mismatches"].values()) or any(candidate_result["mismatches"].values())
            or original_result["output_sha256"] != candidate_result["output_sha256"]):
        raise ValueError((arch, "candidate did not preserve the real ABI behavior", candidate_result))
    return candidate_result


def exercise(checkout, root, binaries):
    archive, slices = universal_archive(checkout, root)
    digest = crc.sha(archive)
    assets = root / "archives"
    assets.mkdir()
    pinned = assets / f"{digest}.a"
    pinned.write_bytes(archive)
    programs = {}
    reports = {}
    for arch, binary in binaries.items():
        project = root / arch
        project.mkdir()
        graph = project / "crc32c.spg.json"
        shutil.copyfile(checkout / "include/crc32c/crc32c.h", project / "upstream-source.h")
        edits = GraphEdits()
        mizume.adopt(edits, digest, from_header=True)
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES":str(assets)}):
            library, receipt = mizume.publish(binary, graph, "adoption", 0, edits.requests[1:])
            if receipt["verified_requirements_count"] != 24:
                raise ValueError(("unexpected count of native requirements", receipt))
            programs[arch] = graph.read_bytes()
            # Break the container's authenticated bytes without changing its format.
            pinned.write_bytes(archive[:-1] + bytes([archive[-1] ^ 1]))
            try:
                envelope, refusal = call(binary, graph, "deliver", dict(revision=1, edits=[],
                    artifact="dylib", output=crc.LIB))
            finally:
                pinned.write_bytes(archive)
        diagnostics, = refusal["diagnostics"]
        if (not envelope["isError"] or diagnostics["code"] != "native_archive_digest_mismatch"
                or graph.read_bytes() != programs[arch] or (project / crc.LIB).exists()):
            raise ValueError(("altered archive was not rejected before publication", refusal))
        reports[arch] = dict(probe(checkout, library, root, arch), verified_requirements=24,
                             changed_archive=diagnostics["code"], mizume_sha256=crc.sha(binary.read_bytes()))
    if programs["arm64"] != programs["x86_64"]:
        raise ValueError("the same pinned archive should make both graphs identical")
    return dict(upstream=crc.UPSTREAM, archive_sha256=digest, archive_slices=slices,
                spg_sha256=crc.sha(programs["arm64"]), targets=reports)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--checkout",type=Path,required=True)
    parser.add_argument("--arm64",type=Path,default=ROOT / "target/release/mizume")
    parser.add_argument("--x86-64",type=Path,required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-crc32c-universal-") as temporary:
        result = exercise(args.checkout.resolve(), Path(temporary).resolve(),
                          dict(zip(ARCHITECTURES,[args.arm64.resolve(),args.x86_64.resolve()],strict=True)))
    print(json.dumps(result,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
