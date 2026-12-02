"""Verify the exact deployed contents of the public v0.13.0 arm64 previews."""

from argparse import ArgumentParser
from hashlib import file_digest
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.files.rooted_release.prepare import project
from benchmarks.files.rooted_release.verify import HEADER, digest, evidence, row

VERSION = "0.13.0"
TARGETS = {
    "macos-arm64": "macos_26_6_2_arm64",
    "linux-arm64": "debian_12_15_arm64",
}
ROOT = Path(__file__).resolve().parents[3]


def verify(binary, assets, work):
    record = ROOT / f"docs/measurements/native-portability/release-build/v{VERSION}.json"
    published = json.loads(record.read_text())
    releases = published["assets_downloaded_without_authentication"]
    checks = {}
    for machine, environment in TARGETS.items():
        compiler_hash = published[environment]["compiler_sha256"]
        prefix = f"mizume-{VERSION}-{machine}"
        name = prefix + ".tar.gz"
        archive = assets / name
        pin = releases[name]["sha256"]
        assert archive.stat().st_size == releases[name]["bytes"]
        manifest, count, size = project(archive, pin, prefix, allow_large=True)
        target = work / prefix
        subprocess.run(["tar", "-xf", archive, "-C", work], check=True, timeout=15)
        binary_from_release = target / "mizume"
        with binary_from_release.open("rb") as data:
            assert file_digest(data, "sha256").hexdigest() == compiler_hash
        compiler_size = binary_from_release.stat().st_size
        assert compiler_size > 8 << 20
        independent = {}
        for path in target.rglob("*"):
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as data:
                    independent[path.relative_to(target).as_posix()] = (file_digest(data, "sha256").hexdigest(),
                                                                      path.stat().st_size)
        rows = {name.decode(): (hash_.decode(), int(amount)) for hash_,amount,name in (
            row.split(b"\t") for row in manifest.splitlines()[1:])}
        assert independent == rows
        approval = digest(manifest)
        accepted = work / f"{machine}.tsv"
        accepted.write_bytes(manifest)
        args = [target, accepted, approval]
        result = subprocess.run([binary, *args], capture_output=True, timeout=20)
        assert result.returncode == 65 and result.stdout == b"", result
        accepted_run = subprocess.run([binary, "--profile", "large", *args], capture_output=True, timeout=20)
        report = evidence(pin, approval, count, size)
        assert (accepted_run.returncode, accepted_run.stdout, accepted_run.stderr) == (0, report, b""), accepted_run

        with binary_from_release.open("r+b") as data:
            data.seek(-1, 2)
            last = data.read(1)
            data.seek(-1, 2)
            data.write(bytes([last[0] ^ 1]))
        invalid = subprocess.run([binary, "--profile", "large", *args], capture_output=True, timeout=20)
        assert invalid.returncode == 65 and not invalid.stdout, invalid
        checks[machine] = {
            "archive_sha256": pin,
            "plan_sha256": approval,
            "report_sha256": digest(report),
            "compiler_bytes": compiler_size,
            "root_entries": count,
            "root_bytes": size,
            "changed_final_byte_withholds_receipt": True,
        }
    return checks



def root_budget(binary, work):
    root = work / "root-budget"
    root.mkdir()
    accepted = work / "boundary.tsv"
    limit = 32 << 20
    first_length = (16 << 20)
    for extra, status in ((0, 0), (1, 65)):
        second_length = limit - first_length - 2 + extra
        rows = []
        for name, length in (("a", first_length), ("b", second_length)):
            with (root / name).open("wb") as leaf:
                leaf.truncate(length)
            rows.append(row(name, b"", size=length, checksum=digest(bytes(length))))
        manifest = HEADER + b"".join(rows)
        accepted.write_bytes(manifest)
        approved = digest(manifest)
        result = subprocess.run([binary, "--profile", "large", root, accepted, approved],
                                capture_output=True, timeout=20)
        assert result.returncode == status, result
        if status == 0:
            expected = evidence(HEADER[:-1].split(b"\t")[1].decode(), approved, 2, limit - 2)
            assert (result.stdout, result.stderr) == (expected, b""), result
        else:
            assert (result.stdout, result.stderr) == (b"", b'{"error":"tree_mismatch","matched":1}\n'), result
    return {"exact_budget_including_eof_checks": limit, "one_byte_over_reports_one_matched_leaf": True}

def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    parser.add_argument("public_assets", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-directory-ranges-") as scratch:
        work = Path(scratch).resolve()
        binary = args.program.resolve()
        checks = {"releases": verify(binary, args.public_assets.resolve(), work),
                  "read_budget": root_budget(binary, work)}
        print(json.dumps(checks, indent=2))


if __name__ == "__main__":
    main()
