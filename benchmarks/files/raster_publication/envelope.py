"""Check native assembly of a single-strip GeoTIFF from approved component bytes."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory, TemporaryFile

import numpy as np
import tifffile

from benchmarks.native.native_process import measured

from .build_mask import MAX_HEADER_BYTES, build
from .publish import digest, verify_and_replace
from .rasters import expected_mask, read_bands, read_stac, verify_mask, write_mask
from .source import SCENES, Window, read_regular_file


def prepare_tiff_prefix(directory, window):
    """Use the independent output check to select a header with one trailing strip."""
    blank = np.zeros((window.height, window.width), dtype=np.uint8)
    template = directory / "template.tif"
    write_mask(template, window, blank, contiguous=True)
    verify_mask(template, window, sha256(blank.tobytes()).hexdigest())
    payload = read_regular_file(template, MAX_HEADER_BYTES + blank.size)
    with tifffile.TiffFile(template) as image:
        page = image.pages[0]
        if image.byteorder != "<" or page.compression != 1 or page.rowsperstrip != window.height:
            raise ValueError("expected an uncompressed, little-endian, single-strip TIFF")
        offset, = page.dataoffsets
        count, = page.databytecounts
    if not 0 < offset <= MAX_HEADER_BYTES or offset + count != len(payload) or count != blank.size:
        raise ValueError("the template must end in a contiguous pixel strip")
    if payload[offset:] != blank.tobytes():
        raise ValueError("the selected suffix is not the sample plane")
    return payload[:offset]


def check_scene(root, dataset, plan, executables, trials):
    scene, window = plan["scene"], Window(**plan["window"])
    if read_stac(dataset / "item-api.json", scene) != plan["item_sha256"]:
        raise ValueError("the Item has changed from the checked plan")
    inputs, receipts = read_bands(scene, window, "gdal", snapshot=dataset / "ranges",
                                  approval=plan["reference"])
    assert all(receipt["pixels_sha256"] == plan["reference"][band]["pixels_sha256"]
               for band, receipt in receipts.items())
    red, nir, scl, header, pending, published = (
        root / name for name in ("red.bin", "nir.bin", "scl.bin", "header.bin", "pending.tif", "checked.tif")
    )
    for path, band in zip((red, nir, scl), inputs, strict=True):
        path.write_bytes(band.tobytes())
    prefix = prepare_tiff_prefix(root, window)
    header.write_bytes(prefix)
    approval = sha256(prefix).hexdigest()
    cells = expected_mask(inputs).tobytes()
    assert sha256(cells).hexdigest() == plan["expected_mask_sha256"]
    prior = sha256(prefix + cells).hexdigest()

    def stage(artifact, *, failure=0, approved_prefix=approval):
        if digest(header) != approved_prefix:
            raise ValueError("the TIFF prefix differs from its approval")
        with TemporaryFile() as stdout, TemporaryFile() as stderr:
            status, usage = measured([artifact, red, nir, scl, header, pending], cwd=root, timeout=15,
                                     stdout=stdout, stderr=stderr)
            stdout.seek(0)
            stderr.seek(0)
            assert status == failure and not stdout.read(), (status, stderr.read())
        return dict(cpu=usage["user_seconds"] + usage["system_seconds"], wall=usage["wall_ns"] / 1e9)

    order = list(executables)
    random = Random(164854)
    result = {name: dict(samples=[], failures={}) for name in order}
    for name in order:
        stage(executables[name])
        verify_mask(pending, window, plan["expected_mask_sha256"])
    for _ in range(trials):
        random.shuffle(order)
        for name in order:
            measurement = stage(executables[name])
            mask = read_regular_file(pending, MAX_HEADER_BYTES + window.width * window.height)
            assert len(mask) == len(prefix) + len(cells) and sha256(mask).hexdigest() == prior
            found, size, counts = verify_and_replace(pending, published, window, plan["expected_mask_sha256"])
            assert found == prior
            result[name]["samples"].append(measurement)
            result[name].update(artifact_sha256=found, artifact_bytes=size, label_counts=counts)

    # The native "place on success" path keeps the prior candidate even before
    # the second independent placement step.
    shifted = Window(window.x + 2, window.y, window.width, window.height)
    wrong_header = prepare_tiff_prefix(root, shifted)
    header.write_bytes(wrong_header)
    stage(executables["copy"], approved_prefix=sha256(wrong_header).hexdigest())
    try:
        verify_and_replace(pending, published, window, plan["expected_mask_sha256"])
    except ValueError as error:
        assert "wrong TIFF coordinate system" in str(error)
    else:
        raise AssertionError("a correct mask at the wrong coordinates was placed")
    assert digest(published) == prior

    header.write_bytes(prefix)
    pending.write_bytes(published.read_bytes())
    with red.open("r+b") as data:
        data.truncate(red.stat().st_size - 1)
    for name, binary in executables.items():
        stage(binary, failure=65)
        assert digest(pending) == prior and digest(published) == prior
        result[name]["failures"]["short_plane"] = 65
    header.write_bytes(prefix[:-1])
    try:
        stage(executables[order[0]])
    except ValueError as error:
        assert str(error) == "the TIFF prefix differs from its approval"
    else:
        raise AssertionError("a changed prefix passed approval")
    assert digest(pending) == prior and digest(published) == prior
    for row in result.values():
        row["median_seconds"] = {key: median(sample[key] for sample in row["samples"]) for key in ("cpu", "wall")}
    return dict(prefix_bytes=len(prefix), prefix_sha256=approval, sample_bytes=window.width * window.height,
                refused_changed_prefix=True, refused_shifted_grid=True, strategies=result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("datasets", type=Path)
    parser.add_argument("--trials", type=int, default=11)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("use a positive trial count")
    result = {}
    with TemporaryDirectory(prefix="mizume-raster-container-") as folder:
        root = Path(folder).resolve()
        executables, receipts = {}, {}
        for strategy in ("loop", "copy"):
            receipt = build(args.compiler, root / strategy, "executable", use_view_word=True, container=strategy)
            executables[strategy] = Path(receipt["artifact"]["output"])
            receipts[strategy] = dict(
                sha256=receipt["artifact"]["sha256"], checks=receipt["verified_requirements_count"],
            )
        for scene in SCENES:
            directory = root / scene
            directory.mkdir()
            source = args.datasets / scene
            plan = json.loads(read_regular_file(source / "approved.json", 1024 * 1024))
            result[scene] = check_scene(directory, source, plan, executables, args.trials)
    print(json.dumps(dict(executables=receipts, trials=args.trials, scenes=result), indent=2))


if __name__ == "__main__":
    main()
