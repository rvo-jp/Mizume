"""Publish the native programs used in the checked GTFS handoff."""

from argparse import ArgumentParser
import json
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT

from .mbta_import import digest


PROGRAMS = ("line-compare", "gtfs-calendar-check", "gtfs-fare-check", "gtfs-stop-times")
MANIFEST = "programs.json"
HANDOFF_OPTIONS = json.loads(Path(__file__).with_name("handoff_options.json").read_text())


def publish(binary, output):
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"toolkit already exists: {output}")
    with TemporaryDirectory(prefix="gtfs-tools-", dir=output.parent) as temporary:
        root = Path(temporary)
        staged = root / "toolkit"
        staged.mkdir()
        verified = {}
        for name in PROGRAMS:
            component, = (ROOT / "apps" / name).glob("*.component.json")
            work = root / name
            work.mkdir()
            publication = publish_component(binary, work / "app.spg.json", component)
            artifact = publication["artifact"]
            copied = staged / name
            copy2(work / name, copied)
            verified[name] = digest(copied)
            if artifact["sha256"] != verified[name]:
                raise ValueError(f"{name} does not match its verified artifact")
        manifest = {"format": 1, "programs": verified}
        (staged / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
        staged.rename(output)
    return manifest


def open_kit(directory):
    manifest = json.loads((directory / MANIFEST).read_text())
    checksums = manifest.get("programs") if isinstance(manifest, dict) else None
    if not isinstance(checksums, dict) or manifest.get("format") != 1 or checksums.keys() != set(PROGRAMS):
        raise ValueError("invalid GTFS toolkit manifest")
    programs = {}
    for name in PROGRAMS:
        path = directory / name
        if path.is_symlink() or not path.is_file() or digest(path) != checksums[name]:
            raise ValueError(f"toolkit executable differs from the manifest: {name}")
        programs[name] = path
    return programs


def add_tool_options(parser):
    def path(value):
        return Path(value).resolve(strict=True)

    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--verifier", type=path, help="select a published line-compare")
    choice.add_argument("--kit", type=path, help="use the prepared toolkit for calendar, fare, stop-time, and native comparisons")
    parser.add_argument(HANDOFF_OPTIONS["fare_products"], dest="fare_checker", type=path,
                        help="check and preserve USD fares in exact minor units")
    parser.add_argument(HANDOFF_OPTIONS["stop_times"], dest="stop_time_projector", type=path,
                        help="use a published gtfs-stop-times to verify identifiers and elapsed seconds")


def resolve_tools(args):
    args.calendar_checker = None
    if args.kit is None:
        return [path for path in (args.verifier, args.fare_checker, args.stop_time_projector)
                if path is not None]
    if args.fare_checker is not None or args.stop_time_projector is not None:
        raise ValueError("--kit already selects the fare and stop-time programs")
    programs = open_kit(args.kit)
    args.verifier = programs["line-compare"]
    args.calendar_checker = programs["gtfs-calendar-check"]
    args.fare_checker = programs["gtfs-fare-check"]
    args.stop_time_projector = programs["gtfs-stop-times"]
    return [args.kit / MANIFEST, *programs.values()]


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        directory = args.output.parent.resolve(strict=True) / args.output.name
        manifest = publish(args.binary, directory)
    except (OSError, ValueError) as error:
        parser.exit(1, json.dumps({"status": "failed", "error": str(error)}) + "\n")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
