"""Check stale GDAL sidecars and edition selection with two saved Sentinel-2 plans."""
import argparse
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from shutil import copyfile
from subprocess import run
import sys

import numpy as np
import rasterio

from .editions import prepare, select, selected
from .publish import verify_and_replace
from .source import Window


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read_observation(dataset):
    pixels = dataset.read(1)
    valid = pixels != 255
    cached_mean = dataset.tags(1).get("STATISTICS_MEAN")
    return {
        "pixels_sha256": sha256(pixels.tobytes()).hexdigest(),
        "transform": dataset.transform.to_gdal(),
        "epsg": dataset.crs.to_epsg(),
        "nodata": dataset.nodata,
        "mean": float(pixels[valid].mean()),
        "cached_mean": float(cached_mean) if cached_mean is not None else None,
        "mask_disagrees": int(np.count_nonzero((dataset.read_masks(1) != 0) != valid)),
        "files": sorted(Path(file).name for file in dataset.files),
    }


def observe(path, *, georef="DEFAULT", siblings=True):
    options = {} if georef == "DEFAULT" else {"GEOREF_SOURCES": georef}
    config = {} if siblings else {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR"}
    with rasterio.Env(**config), rasterio.open(path, **options) as dataset:
        return read_observation(dataset)


def check(approvals, inputs, work, library, auxiliary):
    work.mkdir()
    folder = work / "editions-only"
    folder.mkdir()
    plans = json.loads(approvals.read_bytes())["scenes"]
    old, new = (value["approved_input"] for _, value in sorted(plans.items()))
    assert old["scene"] != new["scene"] and old["window"] == new["window"]
    old_input, new_input = (inputs / plan["scene"] for plan in (old, new))
    old_tiff, new_tiff = (path / "approved-mask.tif" for path in (old_input, new_input))
    window = Window(**new["window"])
    old_reference, new_reference = (observe(path) for path in (old_tiff, new_tiff))
    for approved, expected in ((old, old_reference), (new, new_reference)):
        assert expected["pixels_sha256"] == approved["expected_mask_sha256"]
        assert expected["epsg"] == 32610 and expected["nodata"] == 255
        assert expected["transform"] == (610000, 10, 0, 4270020, 0, -10)
        assert expected["mask_disagrees"] == 0 and expected["cached_mean"] is None

    fixed = {}
    for title, suffix in (("statistics", ".aux.xml"), ("shifted", ".aux.xml"), ("mask", ".msk")):
        public = work / f"{title}.tif"
        sidecar = public.with_name(public.name + suffix)
        copyfile(old_tiff, public)
        copyfile(auxiliary / sidecar.name, sidecar)
        sidecar_sha = digest(sidecar)
        staged = work / "candidate.tif"
        copyfile(new_tiff, staged)
        verify_and_replace(staged, public, window, new["expected_mask_sha256"])
        default = observe(public)
        internal = observe(public, georef="INTERNAL")
        alone = observe(public, siblings=False)
        assert digest(public) == digest(new_tiff) and digest(sidecar) == sidecar_sha
        assert default["pixels_sha256"] == new["expected_mask_sha256"]
        assert alone == new_reference | {"files": [public.name]}, (title, alone)
        fixed[title] = {"sidecar_sha256": sidecar_sha, "default": default, "internal": internal}

    stale = fixed["statistics"]["default"]["cached_mean"]
    assert isclose(stale, old_reference["mean"]) and not isclose(stale, new_reference["mean"])
    assert fixed["shifted"]["default"]["transform"][0] == 610010
    assert fixed["shifted"]["internal"]["transform"] == new_reference["transform"]
    masks = fixed["mask"]
    assert masks["default"]["mask_disagrees"] > 0
    assert masks["internal"]["mask_disagrees"] == masks["default"]["mask_disagrees"]

    library_sha = digest(library)
    first = prepare(folder, old_input / "item.json", old, library, library_sha,
                    snapshot=old_input / "ranges")
    select(folder, first["artifact_sha256"])
    current = folder / "current"
    initial = current.read_bytes(), current.stat().st_ino
    old_path = selected(folder)
    assert observe(old_path) == old_reference | {"files": ["mask.tif"]}

    # Stop an independent writer after it has prepared the complete new TIFF.
    routine = """import json, os, sys
from pathlib import Path
from benchmarks.files.raster_publication.editions import prepare
root,item,plan,library=map(Path,sys.argv[1:5])
prepare(root,item/'item.json',json.loads(plan.read_bytes()),library,sys.argv[5],snapshot=item/'ranges')
os._exit(23)
"""
    plan_file = work / "approved-next.json"
    plan_file.write_text(json.dumps(new))
    child = run([sys.executable, "-c", routine, folder, new_input, plan_file, library, library_sha],
                capture_output=True, timeout=30)
    assert child.returncode == 23 and not child.stdout and not child.stderr, child
    assert (current.read_bytes(), current.stat().st_ino) == initial and selected(folder) == old_path
    assert observe(old_path) == old_reference | {"files": ["mask.tif"]}
    next_path, = set((folder / "editions").glob("*/mask.tif")) - {old_path}
    next_sha = next_path.parent.name
    assert digest(next_path) == next_sha
    assert observe(next_path) == new_reference | {"files": ["mask.tif"]}

    sidecar = next_path.with_name(next_path.name + ".aux.xml")
    copyfile(auxiliary / "shifted.tif.aux.xml", sidecar)
    try:
        select(folder, next_sha)
    except ValueError as error:
        assert "only mask.tif" in str(error), error
    else:
        raise AssertionError("a contaminated next edition was selected")
    assert (current.read_bytes(), current.stat().st_ino) == initial
    sidecar.unlink()
    with rasterio.open(old_path) as held:
        select(folder, next_sha)
        assert read_observation(held) == old_reference | {"files": ["mask.tif"]}
    fresh = selected(folder)
    assert fresh == next_path and old_path != fresh
    assert observe(old_path) == old_reference | {"files": ["mask.tif"]}
    assert observe(fresh) == new_reference | {"files": ["mask.tif"]}
    assert not [p.name for p in folder.iterdir() if p.name.startswith(".current-")]
    return {
        "readers": {"rasterio": rasterio.__version__, "gdal": rasterio.__gdal_version__},
        "old_tiff_sha256": digest(old_tiff), "new_tiff_sha256": digest(new_tiff),
        "expected_means": {"old": old_reference["mean"], "new": new_reference["mean"]},
        "fixed_name": fixed, "empty_directory_control": True,
        "edition_control": {"old": observe(old_path), "new": observe(fresh),
                            "old_edition_sha256": digest(old_path), "new_edition_sha256": digest(fresh),
                            "old_selector_survives_exit": child.returncode,
                            "old_open_handle_survives": True, "unexpected_sibling_refused": True},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("approvals", "inputs", "work", "library", "auxiliary"):
        parser.add_argument(key, type=lambda name: Path(name).resolve())
    print(json.dumps(check(**vars(parser.parse_args())), indent=2))
