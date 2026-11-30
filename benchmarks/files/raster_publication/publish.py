"""Publish a checked, georeferenced mask for a fixed Sentinel-2 window."""

from argparse import ArgumentParser
import ctypes
from dataclasses import asdict
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

from .rasters import expected_mask, read_bands, read_stac, verify_mask, write_mask
from .source import SCENES, Window, read_regular_file


MAX_LIBRARY_BYTES = 8 * 1024 * 1024


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def copy_library(path, approved_sha, staging):
    contents = read_regular_file(path, MAX_LIBRARY_BYTES)
    actual = sha256(contents).hexdigest()
    if actual != approved_sha:
        raise ValueError("the library does not match the approved publication SHA-256")
    local = staging / path.name
    with local.open("xb") as target:
        target.write(contents)
    return local


def classifier(library):
    library = ctypes.CDLL(str(library))
    signature = (ctypes.c_void_p, ctypes.c_size_t)
    function = library.s2_ndvi_mask
    function.argtypes = list(signature * 4)
    function.restype = ctypes.c_int32
    return function


def classify(function, inputs):
    shape = inputs[0].shape
    result = np.full(shape, 165, dtype=np.uint8)
    args = [arg for view in (*inputs, result) for arg in (view.ctypes.data, view.nbytes)]
    status = function(*args)
    if status:
        raise ValueError(f"the mask library rejected the views ({status})")
    return result


def verify_and_replace(candidate, destination, window, expected):
    info = candidate.lstat()
    if not S_ISREG(info.st_mode):
        raise ValueError("the staged GeoTIFF is not a regular file")
    before = digest(candidate)
    counts = verify_mask(candidate, window, expected)
    if digest(candidate) != before:
        raise ValueError("the checked GeoTIFF changed before publication")
    os.replace(candidate, destination)
    return before, info.st_size, counts


def make_plan(item, scene, window, *, snapshot=None):
    window.validate()
    stac_sha = read_stac(item, scene)
    source, reference = read_bands(scene, window, "tifffile", snapshot=snapshot)
    expected = expected_mask(source)
    return dict(
        scene=scene, window=asdict(window), item_sha256=stac_sha, reference=reference,
        expected_mask_sha256=sha256(expected.tobytes()).hexdigest(),
    )


def publish(item, plan, library, approved_library_sha, output, *, snapshot=None):
    if snapshot is not None and output.resolve().is_relative_to(snapshot.resolve()):
        raise ValueError("the output is inside the approved input snapshot")
    start = perf_counter()
    scene, window = plan["scene"], Window(**plan["window"])
    window.validate()
    if read_stac(item, scene) != plan["item_sha256"]:
        raise ValueError("the STAC Item differs from the approval")
    arrays, read = read_bands(scene, window, "gdal", snapshot=snapshot,
                              approval=plan["reference"] if snapshot is not None else None)
    for band, evidence in read.items():
        if evidence["pixels_sha256"] != plan["reference"][band]["pixels_sha256"]:
            raise ValueError(f"the {band} window differs from the approval")
    source_ready = perf_counter()
    with TemporaryDirectory(dir=output.parent, prefix=".mizume-raster-") as pending, \
            TemporaryDirectory(prefix="mizume-raster-library-") as library_dir:
        local = copy_library(library, approved_library_sha, Path(library_dir))
        result = classify(classifier(local), arrays)
        if sha256(result.tobytes()).hexdigest() != plan["expected_mask_sha256"]:
            raise ValueError("the mask library produced unapproved cells")
        actual_mask = result
        measured = perf_counter()
        candidate = Path(pending) / "candidate.tif"
        write_mask(candidate, window, actual_mask)
        published, artifact_size, counts = verify_and_replace(
            candidate, output, window, plan["expected_mask_sha256"],
        )
    finished = perf_counter()
    return dict(scene=scene, window=plan["window"], item_sha256=plan["item_sha256"],
                processor_sha256=approved_library_sha, expected_mask_sha256=plan["expected_mask_sha256"],
                artifact_sha256=published, artifact_bytes=artifact_size, label_counts=counts,
                acquisitions=read, seconds=dict(source=source_ready - start, classifier=measured - source_ready,
                                                tiff=finished - measured))


def main():
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_subparsers(dest="mode", required=True)
    plan = mode.add_parser("plan", help="prepare independent expectations for a known scene and rectangle")
    plan.add_argument("item", type=Path)
    plan.add_argument("scene", choices=SCENES)
    plan.add_argument("rectangle", nargs=4, type=int, metavar=("X", "Y", "WIDTH", "HEIGHT"))
    plan.add_argument("--snapshot", type=Path, help="create a directory with the approved input ranges")
    produce = mode.add_parser("publish", help="publish using expectations produced by plan")
    produce.add_argument("item", type=Path)
    produce.add_argument("plan", type=Path)
    produce.add_argument("library", type=lambda v: Path(v).resolve(strict=True))
    produce.add_argument("library_sha256")
    produce.add_argument("output", type=lambda v: Path(v).absolute())
    produce.add_argument("--snapshot", type=Path, help="read only the approved local ranges")
    args = parser.parse_args()
    if args.mode == "plan":
        if args.snapshot is not None:
            args.snapshot.mkdir()
        result = make_plan(args.item, args.scene, Window(*args.rectangle), snapshot=args.snapshot)
    else:
        data = json.loads(read_regular_file(args.plan, 1024 * 1024))
        for input_file in (args.item, args.plan, args.library):
            if args.output.resolve() == input_file.resolve() or (
                args.output.exists() and args.output.samefile(input_file)
            ):
                raise ValueError("the output aliases one of its inputs")
        result = publish(args.item, data, args.library, args.library_sha256, args.output, snapshot=args.snapshot)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
