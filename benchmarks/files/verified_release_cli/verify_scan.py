"""Check a published gzip tar scanner on the two public release sources."""
from argparse import ArgumentParser
from gzip import decompress
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.tar_member_digests.verify import hash_file, native_expected

from benchmarks.files.public_release_content.verify import APPROVED_MANIFESTS
from benchmarks.native.verified_gzip_range.verify import ASSET_SHA as APPROVED

PRIOR = b"earlier manifest\n"


def observe(executable, payload, approved, output, *, failure=None, manifest=None):
    output.write_bytes(PRIOR)
    args = [*manifest, payload, output] if manifest else [approved, payload, output]
    done = run([executable, *args], capture_output=True, timeout=15)
    if failure:
        assert done.returncode == 65 and done.stdout == b"", done
        assert json.loads(done.stderr) == {"error": failure} and output.read_bytes() == PRIOR, done
    else:
        assert (done.returncode, done.stdout, done.stderr) == (0, b"", b""), done
    return output.read_bytes()


def verify(executable, assets, *, from_manifest=False):
    answers = {}
    with TemporaryDirectory(prefix="mizume-gzip-scanner-check-") as temp:
        directory = Path(temp).resolve()
        for payload in assets:
            approved = APPROVED[payload.name]
            assert hash_file(payload) == approved
            raw = directory/"input.tar"
            raw.write_bytes(decompress(payload.read_bytes()))
            expected, facts = native_expected(raw)
            out = directory/"out.tsv"
            truncated = directory/"truncated.gz"
            truncated.write_bytes(payload.read_bytes()[:-1])
            if from_manifest:
                tag = "v" + payload.name.removeprefix("mizume-").removesuffix("-source.tar.gz")
                manifest = payload.parent/"SHA256SUMS"
                manifest_pin = APPROVED_MANIFESTS[tag]
                assert hash_file(manifest)==manifest_pin
                command = [manifest,manifest_pin,payload.name]
                assert observe(executable,payload,approved,out,manifest=command)==expected
                observe(executable,truncated,approved,out,manifest=command,failure="sha256_mismatch")
                wrong_pin = [manifest,"0"*64,payload.name]
                observe(executable,directory/"missing",approved,out,manifest=wrong_pin,failure="manifest_approval_mismatch")
                handoff = directory/"truncated.sha256"
                handoff.write_text(f"{hash_file(truncated)}  {payload.name}\n")
                observe(executable,truncated,approved,out,manifest=[handoff,hash_file(handoff),payload.name],failure="invalid_source_tar")
            else:
                assert observe(executable,payload,approved.upper(),out)==expected
                observe(executable,payload,"0"*64,out,failure="sha256_mismatch")
                observe(executable,truncated,approved,out,failure="sha256_mismatch")
                observe(executable,truncated,hash_file(truncated),out,failure="invalid_source_tar")
            answers[payload.name] = {
                **facts, "compressed_sha256": approved, "manifest_sha256": sha256(expected).hexdigest(),
                "list_entries": len(expected.splitlines()), "failed_cases_retaining_prior": 3,
            }
        assert set(answers) == set(APPROVED)
    return {"binary_sha256": hash_file(executable), "archives": answers}


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("executable", type=lambda argument: Path(argument).resolve())
    p.add_argument("archives", nargs=2, type=lambda argument: Path(argument).resolve())
    p.add_argument("--from-manifest", action="store_true")
    options = p.parse_args()
    print(json.dumps(verify(options.executable, options.archives, from_manifest=options.from_manifest), indent=2))
