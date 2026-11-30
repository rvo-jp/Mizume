"""Compare two real gzip directories and try to retain publication on the same SPG."""
import gzip
from hashlib import sha256
import json
from os import environ
from pathlib import Path
import struct
from subprocess import run
import sys


def rejects_unknown_output_effect(compiler, work, graph_name, artifact):
    snapshot = work / graph_name
    published = work / artifact
    old = snapshot.read_bytes()
    executable_hash = sha256(published.read_bytes()).hexdigest()
    graph = json.loads(old)
    entry = graph["entry"]
    destination = graph["nodes"][str(entry)]["params"][1]
    condition = dict(kind="requirement", retained=True, targets=[entry],
                     statement="Defer output until the input has closed", publish_output_on_success=destination)
    request = dict(revision=graph["revision"], edits=[dict(op="insert", node=condition)],
                   output="protected", receipt="summary")
    result = run([compiler, "call", snapshot, "deliver", json.dumps(request)], cwd=work, timeout=10,
                 capture_output=True, env=environ | {"MIZUME_NATIVE_ARCHIVES": str(work / "archives")})
    refusal = json.loads(result.stdout)
    assert result.returncode != 0
    assert any(datum["code"] == "output_commit_unknown_effect" for datum in refusal["diagnostics"])
    assert not (work / "protected").exists() and snapshot.read_bytes() == old
    assert sha256(published.read_bytes()).hexdigest() == executable_hash
    return refusal


def main(compiler, work, archive, manifest):
    published = work / "expand-directory"
    refusals = {
        artifact: rejects_unknown_output_effect(compiler, work, name, artifact)
        for artifact, name in (("expand-directory", "decode.spg.json"), ("select-pmtiles", "tile.spg.json"))
    }
    capture = json.loads(manifest.read_bytes())
    leaf = capture["windows"][1]
    results = {}
    with archive.open("rb") as file:
        root_offset, root_length = struct.unpack_from("<QQ", file.read(127), 8)
        for label, offset, length in (("root", root_offset, root_length), ("leaf", leaf["offset"], leaf["length"])):
            file.seek(offset)
            expected = gzip.decompress(file.read(length))
            output = work / f"{label}.dir"
            command = [published, archive, output, str(offset), str(length)]
            run([*command, str(len(expected))], check=True, timeout=5)
            actual = output.read_bytes()
            assert actual == expected
            failure = run([*command, str(len(expected) - 1)], timeout=5).returncode
            assert failure == 65 and output.read_bytes() == expected
            results[label] = dict(
                offset=offset, compressed_bytes=length, uncompressed_bytes=len(expected),
                sha256=sha256(actual).hexdigest(), full_capacity_success=True,
                short_capacity_exit=failure, retained_after_short_capacity=True,
            )
    result = {
        "compiler_sha256": sha256(compiler.read_bytes()).hexdigest(),
        "executables_sha256": {
            artifact: sha256((work / artifact).read_bytes()).hexdigest()
            for artifact in refusals
        },
        "archive_sha256": sha256((work / "archive.a").read_bytes()).hexdigest(),
        "verified_conditions": {
            artifact: json.loads((work / receipt).read_bytes())["verified_requirements_count"]
            for artifact, receipt in (("expand-directory", "delivery.json"), ("select-pmtiles", "tile-delivery.json"))
        },
        "observations": results,
        "rejected_publish": refusals,
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main(*(Path(arg).resolve() for arg in sys.argv[1:]))
