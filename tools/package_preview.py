"""Assemble a preview from a fixed Git commit and verified native inputs."""

import argparse
from gzip import GzipFile
from hashlib import file_digest, sha256
import json
from os.path import lexists
from pathlib import Path
import re
from shutil import copyfile, copytree
from subprocess import Popen, PIPE, run
from tarfile import open as tar_open
from tempfile import TemporaryDirectory
import tomllib

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {
    "macos-arm64": {"triple": "aarch64-apple-darwin", "receipt": "darwin arm64"},
    "linux-arm64": {"triple": "aarch64-unknown-linux-gnu", "receipt": "linux aarch64"},
}
NOTICE_NAMES = ("license", "licence", "copying", "copyright", "notice")
EXAMPLES = ("create.jsonl", "tsv.jsonl", "update.jsonl")
APPLICATIONS = {
    "release-diff": "apps/release-diff/diff.component.json",
    "pmtiles-tile": "apps/pmtiles-tile/tile.component.json",
    "pmtiles-vector-properties": "apps/pmtiles-vector-properties/vector.component.json",
    "zip-member": "apps/zip-member/extract.component.json",
    "gtfs-pathway-audit": "apps/gtfs-pathway-audit/audit.component.json",
}
APPLICATIONS_WITHOUT_ARCHIVES = {"gtfs-pathway-audit"}


def git(*args):
    return run(["git", *args], cwd=ROOT, stdout=PIPE, check=True).stdout


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def cargo_packages(payload, version):
    metadata = json.loads((payload / "cargo-metadata.json").read_bytes())
    packages = {entry["id"]: entry for entry in metadata["packages"]}
    resolve = metadata["resolve"]
    root = resolve["root"]
    if (packages[root]["name"], packages[root]["version"]) != ("mizume", version):
        raise ValueError("Cargo metadata must come from the preview source")
    dependencies = {entry["id"]: entry["dependencies"] for entry in resolve["nodes"]}
    pending = list(dependencies[root])
    seen = {root}
    resolved = []
    while pending:
        identifier = pending.pop()
        if identifier in seen:
            continue
        seen.add(identifier)
        resolved.append(packages[identifier])
        pending.extend(dependencies[identifier])
    return sorted(resolved, key=lambda entry: (entry["name"], entry["version"]))


def notices(payload, folder, target, version, commit):
    notices_dir = folder / "notices"
    rows = [f"# Third-party notices for the {target} preview", "",
            "Packages resolved for this build, including build-time dependencies.", "",
            "| Package | Version | License |", "| --- | --- | --- |"]
    for package in cargo_packages(payload, version):
        name, crate_version = package["name"], package["version"]
        slug = f"{name}-{crate_version}"
        source = Path(package["manifest_path"]).parent
        files = {path for path in source.iterdir()
                 if path.is_file() and path.name.lower().startswith(NOTICE_NAMES)}
        declared = source / package["license_file"] if package["license_file"] else None
        if not files and declared is None:
            raise ValueError(f"Cannot find license or notice files for {slug}")
        crate_dir = notices_dir / slug
        crate_dir.mkdir(parents=True)
        for path in sorted(files):
            copyfile(path, crate_dir / path.name)
        if declared is not None and declared not in files:
            destination = crate_dir / declared.name
            if destination.exists():
                destination = crate_dir / "declared" / declared.name
                destination.parent.mkdir()
            copyfile(declared, destination)
        license = package["license"] or package["license_file"]
        rows.append(f"| [{name}](notices/{slug}/) | {crate_version} | {license} |")

    rust = payload / "rust-standard-library"
    if not (rust / "COPYRIGHT-library.html").is_file():
        raise ValueError("Use the notice files from the compiler's Rust toolchain")
    copytree(rust, notices_dir / rust.name)
    licenses = sorted(payload.glob("zlib-*/LICENSE"))
    if len(licenses) != 1:
        raise ValueError("Provide the approved zlib checkout's license in one zlib-<version> directory")
    zlib = licenses[0].parent.name
    (notices_dir / zlib).mkdir()
    copyfile(licenses[0], notices_dir / zlib / "LICENSE")
    zlib_apps = ", ".join(f"`{name}`" for name in APPLICATIONS if name not in APPLICATIONS_WITHOUT_ARCHIVES)
    rows.extend(["", "See the [Rust standard library copyright notices](notices/rust-standard-library/COPYRIGHT-library.html).",
                 "", f"The bundled applications ({zlib_apps}) and their approved archives include zlib v{zlib.removeprefix('zlib-')}.",
                 f"See `notices/{zlib}/LICENSE`.", ""])
    vector_notices = Path("apps/pmtiles-vector-properties/notices")
    vector_dir = notices_dir / "pmtiles-vector-properties"
    vector_dir.mkdir()
    for name in ("vtzero-LICENSE", "protozero-LICENSE", "protozero-LICENSE.from_folly"):
        (vector_dir / name).write_bytes(git("show", f"{commit}:{(vector_notices / name).as_posix()}"))
    rows.extend(["`pmtiles-vector-properties` also includes vtzero and protozero, including material from Folly.",
                 "See [their notices](notices/pmtiles-vector-properties/).", ""])
    (folder / "THIRD_PARTY_NOTICES.md").write_text("\n".join(rows), encoding="utf-8")


def tar_header(info):
    info.uid = info.gid = info.mtime = 0
    info.uname = info.gname = "root"
    info.mode = 0o755 if info.isdir() or info.mode & 0o111 else 0o644
    return info


def source_archive_digest(commit):
    with Popen(["git", "archive", "--format=tar", commit], cwd=ROOT, stdout=PIPE) as process:
        result = file_digest(process.stdout, "sha256").hexdigest()
        if process.wait() != 0:
            raise ValueError("git archive did not complete")
    return result


def checked_executables(payload, target, commit, source_sha256, components):
    receipt = json.loads((payload / "components.json").read_bytes())
    if receipt.get("source_commit") != commit:
        raise ValueError(f"Component verification used a different source commit on {target}")
    if receipt.get("source_archive_sha256") != source_sha256:
        raise ValueError(f"Component verification did not use the tagged source archive on {target}")
    if receipt.get("target") != TARGETS[target]["receipt"] or receipt.get("required_unverified") != []:
        raise ValueError(f"Component verification did not complete for {target}")
    executables = {"mizume": receipt["binary_sha256"]}
    for name, component in components.items():
        check = receipt.get("apps", {}).get(name, {})
        count = check.get("verified")
        if (
            type(count) is not int or count < 1 or "failure" in check or "skipped" in check
            or check.get("source_sha256") != sha256(component).hexdigest()
        ):
            raise ValueError(f"Verification for {name} does not match the tagged component on {target}")
        executables[name] = check["executable_sha256"]
    return executables


def approved_archives(components, target):
    triple = TARGETS[target]["triple"]
    pins = set()
    for name, component in components.items():
        dependencies = [node for node in json.loads(component)["nodes"].values()
                        if node["kind"] == "native_archive"]
        if name in APPLICATIONS_WITHOUT_ARCHIVES:
            if dependencies:
                raise ValueError(f"Unexpected native archives declared for {name} on {target}")
            continue
        if not dependencies:
            raise ValueError(f"No native archives declared for {name} on {target}")
        for dependency in dependencies:
            pin = (dependency.get("targets") or {}).get(triple)
            if not isinstance(pin, str) or not re.fullmatch(r"[a-f0-9]{64}", pin):
                raise ValueError(f"Missing or malformed native archive pin for {name} on {target}")
            pins.add(pin)
    return sorted(pins)


def binary_archive(output, payload, target, version, commit, executables, approved):
    name = f"mizume-{version}-{target}"
    destination = output / f"{name}.tar.gz"
    with TemporaryDirectory(dir=output) as temporary:
        folder = Path(temporary) / name
        folder.mkdir()
        for executable, expected in executables.items():
            staged = folder / executable
            copyfile(payload / executable, staged)
            if digest(staged) != expected:
                raise ValueError(f"Staged {executable} does not match verified executable for {target}")
            staged.chmod(0o755)
        copyfile(payload / "README.md", folder / "README.md")
        (folder / "LICENSE").write_bytes(git("show", f"{commit}:LICENSE"))
        (folder / "SOURCE_COMMIT").write_text(commit + "\n", encoding="utf-8")
        (folder / "examples").mkdir()
        for example in EXAMPLES:
            (folder / "examples" / example).write_bytes(git("show", f"{commit}:examples/{example}"))
        (folder / "native-archives").mkdir()
        for pin in approved:
            archive = payload / f"{pin}.a"
            staged = folder / "native-archives" / archive.name
            copyfile(archive, staged)
            if digest(staged) != pin:
                raise ValueError(f"Native archive {archive.name} does not match the tagged approval for {target}")
        notices(payload, folder, target, version, commit)
        with destination.open("xb") as archive_stream:
            with GzipFile(filename="", fileobj=archive_stream, mode="wb", mtime=0) as compressed:
                with tar_open(fileobj=compressed, mode="w") as tar:
                    tar.add(folder, arcname=name, filter=tar_header)
    return destination


def assemble(commit, output, payloads):
    output = output.parent.resolve() / output.name
    if lexists(output):
        raise FileExistsError(f"Choose a new preview output directory: {output}")
    if not re.fullmatch(r"[a-f0-9]{40}", commit) or git("cat-file", "-t", commit) != b"commit\n":
        raise ValueError("Use the full Git commit ID of the distribution candidate")
    version = tomllib.loads(git("show", f"{commit}:Cargo.toml").decode())["package"]["version"]
    prefix = f"mizume-{version}-source"
    components = {name: git("show", f"{commit}:{source}") for name, source in APPLICATIONS.items()}
    source_sha256 = source_archive_digest(commit)
    checked = {target: (checked_executables(payload, target, commit, source_sha256, components),
                       approved_archives(components, target))
               for target, payload in payloads.items()}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".mizume-preview-") as temporary:
        complete = Path(temporary) / "complete"
        complete.mkdir()
        source_archive = complete / f"{prefix}.tar.gz"
        with source_archive.open("xb") as destination:
            with GzipFile(filename="", fileobj=destination, mode="wb", mtime=0) as compressed:
                with Popen(["git", "archive", "--format=tar", f"--prefix={prefix}/", commit],
                           cwd=ROOT, stdout=PIPE) as source:
                    while contents := source.stdout.read(1024 * 1024):
                        compressed.write(contents)
                    if source.wait() != 0:
                        raise ValueError("git archive did not complete")
        archives = [source_archive]
        for target, payload in payloads.items():
            path = binary_archive(complete, payload, target, version, commit, *checked[target])
            archives.append(path)
        manifest = "".join(f"{digest(path)}  {path.name}\n" for path in sorted(archives))
        (complete / "SHA256SUMS").write_text(manifest, encoding="utf-8")
        if lexists(output):
            raise FileExistsError(f"Choose a new preview output directory: {output}")
        complete.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commit")
    parser.add_argument("output", type=Path)
    for target in TARGETS:
        parser.add_argument("--" + target, type=Path)
    args = parser.parse_args()
    payloads = {target: getattr(args, target.replace("-", "_")) for target in TARGETS}
    payloads = {target: path for target, path in payloads.items() if path is not None}
    if not payloads:
        parser.error("supply at least one verified native payload")
    assemble(args.commit, args.output, payloads)
