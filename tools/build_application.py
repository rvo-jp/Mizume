"""Publish an application from this source distribution with a Mizume executable."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
from shutil import copyfile, rmtree, which
from subprocess import DEVNULL, run
import sys
from tempfile import mkdtemp

ROOT = Path(__file__).resolve().parents[1]


def prepare_component(component, directory):
    """Place the component and its declared standard module files for assembly."""
    data = component.read_bytes()
    spec = json.loads(data)
    dependencies = {item["source"]["snapshot"] for item in spec.get("dependencies", [])}
    for snapshot in sorted(dependencies):
        if Path(snapshot).name != snapshot or not snapshot.endswith(".spg.json"):
            raise ValueError(f"invalid standard module filename: {snapshot!r}")
        copyfile(ROOT / "stdlib" / snapshot, directory / snapshot)
    (directory / component.name).write_bytes(data)
    return dict(revision=0, output=component.parent.name,
                edits=[dict(op="assemble_component", component=component.name)])


def verified_executable(executable, evidence):
    artifact = evidence.get("artifact", {})
    if artifact.get("status") != "published":
        raise ValueError(f"verified artifact was not published: {artifact}")
    with executable.open("rb") as output:
        if artifact.get("sha256") != file_digest(output, "sha256").hexdigest():
            raise ValueError("published executable differs from the verified artifact")
    return artifact


def application(name):
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError(f"invalid application name: {name!r}")
    directory = ROOT / "apps" / name
    if not directory.is_dir():
        raise ValueError(f"unknown application: {name!r}")
    components = sorted(directory.glob("*.component.json"))
    if len(components) != 1:
        raise ValueError(f"{name!r} needs one application component")
    return components[0]


def publish(binary, component, directory=None):
    binary = binary.resolve()
    if not binary.is_file() or not which(str(binary)):
        raise ValueError(f"Mizume executable is unavailable: {binary}")
    name = component.parent.name
    temporary = directory is None
    if temporary:
        directory = Path(mkdtemp(prefix=f"mizume-{name}-"))
    else:
        directory = directory.parent.resolve() / directory.name
        directory.mkdir(mode=0o700)

    try:
        args = prepare_component(component, directory)
        graph = directory / f"{name}.spg.json"
        environment = os.environ.copy()
        if archive_dir := environment.get("MIZUME_NATIVE_ARCHIVES"):
            environment["MIZUME_NATIVE_ARCHIVES"] = str(Path(archive_dir).resolve())
        else:
            packaged = binary.parent / "native-archives"
            if packaged.is_dir():
                environment["MIZUME_NATIVE_ARCHIVES"] = str(packaged)
        result = run([binary, "call", graph, "deliver", json.dumps({**args, "receipt": "summary"})],
                     cwd=directory, env=environment, stdin=DEVNULL, capture_output=True, text=True)
        if result.returncode != 0:
            raise ValueError(result.stdout.strip() or result.stderr.strip()
                             or f"Mizume deliver failed with status {result.returncode}")
        receipt = json.loads(result.stdout)
        executable = directory / args["output"]
        artifact = verified_executable(executable, receipt)
        return dict(executable=str(executable), graph=str(graph), sha256=artifact["sha256"],
                    verified_requirements=receipt["verified_requirements_count"])
    except BaseException:
        if temporary:
            rmtree(directory, ignore_errors=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application", help="Application directory name under apps/.")
    parser.add_argument("--mizume", required=True, type=Path)
    parser.add_argument("--directory", type=Path, help="Create and publish in this new directory.")
    args = parser.parse_args()
    try:
        receipt = publish(args.mizume, application(args.application), args.directory)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
