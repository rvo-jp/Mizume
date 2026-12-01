"""Extract, check, and publish a PNG tile from a local PMTiles archive."""

from argparse import ArgumentParser
from pathlib import Path
from subprocess import DEVNULL, TimeoutExpired, run
from tempfile import TemporaryDirectory


def extract(selector, png_export, archive, destination, zoom, column, row):
    if destination.is_symlink() or (destination.exists() and not destination.is_file()):
        raise ValueError("destination must be a regular file or a new file")
    if archive.exists() and destination.exists() and archive.samefile(destination):
        raise ValueError("destination is the input archive")

    with TemporaryDirectory(dir=destination.parent, ignore_cleanup_errors=True) as directory:
        private = Path(directory)
        raw, ready = private / "raw.png", private / "ready.png"
        selected = run([selector, archive, raw, zoom, column, row], stdout=DEVNULL, timeout=10)
        if selected.returncode:
            return selected.returncode
        verified = run([png_export, raw, ready], stdout=DEVNULL, timeout=10)
        if verified.returncode:
            return verified.returncode
        ready.replace(destination)
    return 0


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--selector", type=Path, required=True)
    parser.add_argument("--png-export", type=Path, required=True)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("zoom")
    parser.add_argument("column")
    parser.add_argument("row")
    arguments = vars(parser.parse_args())
    for tool in ("selector", "png_export"):
        arguments[tool] = arguments[tool].absolute()
    try:
        status = extract(**arguments)
    except ValueError as error:
        parser.exit(64, f"{error}\n")
    except (OSError, TimeoutExpired) as error:
        parser.exit(74, f"{error}\n")
    if status < 0:
        parser.exit(74, f"tile processing ended with signal {-status}\n")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
