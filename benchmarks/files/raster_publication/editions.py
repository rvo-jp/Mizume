"""Publish a verified single GeoTIFF under a fresh path and select it for new readers."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .publish import publish
from .source import read_regular_file


EDITION = re.compile(r"[0-9a-f]{64}")
TIFF_LIMIT = 8 * 1024 * 1024


def edition_path(root, name):
    if not EDITION.fullmatch(name):
        raise ValueError("invalid raster edition")
    return root / "editions" / name / "mask.tif"


def selected(root):
    """Resolve the current record once. The caller keeps the concrete edition path."""
    selector = read_regular_file(root / "current", 65)
    if len(selector) != 65 or selector[-1:] != b"\n":
        raise ValueError("invalid edition record")
    image = edition_path(root, selector[:-1].decode("ascii"))
    if not image.is_file():
        raise ValueError("selected raster is missing")
    return image


def inspect_edition(image):
    if image.parent.is_symlink() or image.is_symlink():
        raise ValueError("an edition must own its raster")
    if {path.name for path in image.parent.iterdir()} != {image.name}:
        raise ValueError("a new raster edition must contain only mask.tif")
    if sha256(read_regular_file(image, TIFF_LIMIT)).hexdigest() != image.parent.name:
        raise ValueError("the edition bytes differ from the approved GeoTIFF")


def prepare(root, item, plan, library, approved_sha, *, snapshot=None):
    """Keep the old selector while the new image is written and verified."""
    versions = root / "editions"
    versions.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=versions, prefix=".draft-") as folder:
        candidate = Path(folder) / "mask.tif"
        receipt = publish(item, plan, library, approved_sha, candidate, snapshot=snapshot)
        name = receipt["artifact_sha256"]
        image = edition_path(root, name)
        if not image.parent.exists():
            os.rename(candidate.parent, image.parent)
        inspect_edition(image)
    return receipt


def select(root, name):
    """Switch the selector once the complete edition has passed the check."""
    inspect_edition(edition_path(root, name))
    pending = NamedTemporaryFile(mode="wb", dir=root, prefix=".current-", delete=False)
    path = Path(pending.name)
    try:
        with pending:
            pending.write(f"{name}\n".encode("ascii"))
        os.replace(path, root / "current")
    finally:
        path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("item", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("library", type=Path)
    parser.add_argument("approved_library_sha256")
    parser.add_argument("--snapshot", type=Path)
    args = parser.parse_args()
    plan = json.loads(read_regular_file(args.plan, 1024 * 1024))
    receipt = prepare(args.root, args.item, plan, args.library, args.approved_library_sha256,
                      snapshot=args.snapshot)
    select(args.root, receipt["artifact_sha256"])
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
