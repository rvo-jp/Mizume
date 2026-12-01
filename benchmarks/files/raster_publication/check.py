"""Reproduce the negative controls with independently approved Sentinel-2 ranges."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copy2, copytree
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import rasterio

from benchmarks.support import call, capture_process, compile_probe

from . import publish as publisher
from .build_mask import build, program
from .rasters import BYTES_PER_ASSET, expected_mask, read_bands, write_mask
from .source import MAX_PIXELS, SCENES, RangeInput, Window, asset


def check_grid(data, plan, inputs):
    scene, window = plan["scene"], Window(**plan["window"])
    source = asset(scene, "SCL", *SCENES[scene][2])
    with RangeInput(source, BYTES_PER_ASSET, offline=True) as stream:
        stream.load_approved(data / "ranges" / "SCL", plan["reference"]["SCL"]["ranges"])
        with rasterio.open(stream.name, opener=stream.reopen) as scl:
            west, north = window.transform[2], window.transform[5]
            r0, c0 = scl.index(west + 5, north - 5)
            r1, c1 = scl.index(west + window.width * 10 - 5, north - window.height * 10 + 5)
            coarse = scl.read(1, window=((r0, r1 + 1), (c0, c1 + 1)))
            assert c0 == window.x // 2 and r0 == window.y // 2
            assert np.unique(coarse).size > 1
            for dy in (0, 1):
                for dx in (0, 1):
                    assert np.array_equal(inputs[2][dy::2, dx::2], coarse)
    return int(inputs[2].size)


def check_placement(root, data, plan, arrays, library, previous):
    window, snapshot = Window(**plan["window"]), data / "ranges"
    expected = plan["expected_mask_sha256"]
    accepted_sha = publisher.digest(library)
    output = root / "visible.tif"
    copy2(previous, output)
    before = publisher.digest(output)
    item = data / "item-api.json"
    candidate = root / "candidate.tif"
    failures = {}

    def refuse(name, expected_message, operation):
        try:
            operation()
        except (ValueError, FileNotFoundError) as error:
            assert expected_message in str(error), (name, error)
            failures[name] = expected_message
        else:
            raise AssertionError(f"the {name} control was accepted")
        assert publisher.digest(output) == before, name

    def publish(*, metadata=item, approved=snapshot, artifact_sha=accepted_sha):
        return publisher.publish(metadata, plan, library, artifact_sha, output, snapshot=approved)

    def staged(mask, **grid_settings):
        write_mask(candidate, window, mask, **grid_settings)
        return publisher.verify_and_replace(candidate, output, window, expected)

    adjacent = Window(window.x + 2, window.y, window.width, window.height)
    wrong_grid, _ = read_bands(plan["scene"], adjacent, "tifffile",
                               snapshot=snapshot, approval=plan["reference"])
    refuse("neighboring_cells", "published cells differ", lambda: staged(expected_mask(wrong_grid)))
    refuse("shifted_origin", "wrong TIFF coordinate system", lambda: staged(expected_mask(arrays), pixel_origin_shift=1))
    refuse("wrong_nodata", "wrong TIFF NoData", lambda: staged(expected_mask(arrays), nodata=254))
    refuse("wrong_library", "approved publication SHA-256", lambda: publish(artifact_sha="0" * 64))

    wrong_item = root / "item.json"
    wrong_item.write_bytes(item.read_bytes() + b"\n")
    refuse("changed_stac", "STAC Item differs", lambda: publish(metadata=wrong_item))
    changed = root / "ranges"
    copytree(snapshot, changed)
    start = plan["reference"]["B04"]["ranges"][0]["start"]
    stop = plan["reference"]["B04"]["ranges"][0]["stop"]
    extent = changed / "B04" / f"{start}-{stop}.bin"
    initial_extent = publisher.digest(extent)
    refuse("snapshot_as_output", "output is inside the approved input snapshot", lambda: publisher.publish(
        item, plan, library, accepted_sha, extent, snapshot=changed,
    ))
    assert publisher.digest(extent) == initial_extent
    with extent.open("r+b") as payload:
        first = payload.read(1)
        payload.seek(0)
        payload.write(bytes([first[0] ^ 1]))
    refuse("corrupted_range", "approved range differs", lambda: publish(approved=changed))
    extent.unlink()
    refuse("missing_range", extent.name, lambda: publish(approved=changed))

    def changing_writer(path, window, mask):
        mask[0, 0] ^= np.uint8(1)
        write_mask(path, window, mask)

    with patch.object(publisher, "write_mask", changing_writer):
        refuse("changed_buffer_and_tiff", "published cells differ", publish)
    latest = publish()
    assert before != latest["artifact_sha256"] == publisher.digest(output)
    return dict(previous_sha256=before, updated_sha256=latest["artifact_sha256"], refusals=failures)


def probe_input(name, values):
    data = values.tobytes()
    lines = ["    " + '"' + "".join(f"\\x{value:02x}" for value in data[i:i + 64]) + '"'
             for i in range(0, len(data), 64)]
    return f"static const uint8_t {name}[] =\n" + "\n".join(lines) + ";\n"


def check_delivery(root, compiler, arrays, plan, base_directory, base_receipt):
    expected = expected_mask(arrays)
    assert sha256(expected.tobytes()).hexdigest() == plan["expected_mask_sha256"]
    red, nir, classes = arrays
    real_regression = np.isin(classes, [4, 5, 6]) & (red >= 1000) & (nir < 1000)
    real_regression &= red.astype(np.int64) + nir > 2000
    changed_cells = int(np.count_nonzero(real_regression))
    assert changed_cells > 0
    lines = (probe_input(name, samples) for name, samples in zip(
        ("red", "nir", "scl", "expected"), (*arrays, expected)))
    probe = compile_probe(base_directory, "full-mask-check", """
#include <dlfcn.h>
#include <string.h>
#include "mask.h"
""" + "".join(lines) + """
static uint8_t mask[sizeof(expected) - 1];

int main(int argc, char **argv) {
    if (argc != 2) return 10;
    void *image = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!image) return 11;
    __typeof__(&s2_ndvi_mask) value = (__typeof__(&s2_ndvi_mask))dlsym(image, "s2_ndvi_mask");
    if (!value) return 12;
    int32_t status = value(red, sizeof(red) - 1, nir, sizeof(nir) - 1,
                           scl, sizeof(scl) - 1, mask, sizeof(mask));
    return !status && !memcmp(mask, expected, sizeof(mask)) ? 0 : 23;
}
""")
    graph = base_directory / "mask.spg.json"
    artifact = base_receipt["artifact"]["output"]
    published = Path(artifact)
    candidate = published.with_name("checked-mask" + published.suffix)
    untreated = published.with_name("ungated-mask" + published.suffix)
    good = publisher.digest(published)
    prior = graph.read_bytes()
    policy = root / "probe.json"
    policy.write_text(json.dumps(dict(format=1, artifact="dylib", native_probe=probe)))

    _, nir_minimum = program()
    change = dict(op="replace", id=nir_minimum, node=dict(kind="i32", value=-65536))
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        response, result = call(compiler, graph, "deliver",
                                dict(revision=1, edits=[change], output=candidate.name))
        assert response["isError"], result
        assert [detail["code"] for detail in result["diagnostics"]] == ["release_probe_failed"], result
        diagnostic, = result["diagnostics"]
        assert diagnostic["release_probe_execution"] == dict(status="exited", code=23), diagnostic
        assert not candidate.exists() and graph.read_bytes() == prior and publisher.digest(published) == good
        response, passed = call(compiler, graph, "deliver", dict(revision=1, edits=[], output=candidate.name))
        assert not response["isError"], passed
        assert publisher.digest(candidate) == passed["native_probe"]["artifact_sha256"]

    response, ungated = call(compiler, graph, "deliver",
                             dict(revision=1, edits=[change], artifact="dylib", output=untreated.name,
                                  receipt="summary"))
    assert not response["isError"], ungated
    actual = publisher.classify(publisher.classifier(untreated), arrays)
    assert np.array_equal(actual != expected, real_regression)
    assert ungated["verified_requirements_count"] == base_receipt["verified_requirements_count"] == 7
    return dict(cells=int(expected.size), changed_cells=changed_cells, rejection=diagnostic,
                accepted=passed["native_probe"],
                retained_examples_with_fault=ungated["verified_requirements_count"])


def check_native_cli(root, data, plan, arrays, executable, approval, local_tiff_sha):
    output = root / "from-executable.tif"
    actual = publisher.publish(data / "item-api.json", plan, executable, approval,
                               output, snapshot=data / "ranges", native_cli=True)
    assert actual["artifact_sha256"] == local_tiff_sha
    red, nir, scl, visible = (root / f"{name}.bin" for name in ("red", "nir", "scl", "mask"))
    command = [executable, red, nir, scl, visible]
    for path, band in zip((red, nir, scl), arrays, strict=True):
        path.write_bytes(band.tobytes())

    def run(expected):
        status, stdout, stderr, _ = capture_process(command, root, 15)
        assert status == expected, (status, stdout, stderr)
        assert publisher.digest(visible) == plan["expected_mask_sha256"]
        return status

    run(0)
    with red.open("r+b") as stream:
        stream.truncate(red.stat().st_size - 1)
    truncated = run(65)
    red.unlink()
    missing = run(74)
    with red.open("xb") as stream:
        stream.truncate(2 * MAX_PIXELS + 1)
    oversize = run(65)
    return dict(processor_sha256=actual["processor_sha256"], tiff_sha256=actual["artifact_sha256"],
                mask_sha256=actual["expected_mask_sha256"], refused=dict(
                    truncated=truncated, missing=missing, oversize=oversize))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda arg: Path(arg).resolve(strict=True))
    parser.add_argument("datasets", type=Path, help="approved.json, item-api.json, ranges/, approved-mask.tif per scene")
    parser.add_argument("--native-executable", type=lambda arg: Path(arg).resolve(strict=True))
    parser.add_argument("--native-executable-sha256")
    args = parser.parse_args()
    if bool(args.native_executable) != bool(args.native_executable_sha256):
        parser.error("supply the executable and its publication SHA-256 together")
    results = {}
    with TemporaryDirectory(prefix="mizume-raster-controls-") as pending:
        parent = Path(pending)
        for scene in SCENES:
            root = parent / scene
            root.mkdir()
            data = args.datasets / scene
            plan = json.loads((data / "approved.json").read_text())
            arrays, _ = read_bands(scene, Window(**plan["window"]), "tifffile",
                                   snapshot=data / "ranges", approval=plan["reference"])
            build_directory = root / "mask"
            base_receipt = build(args.compiler, build_directory, "dylib")
            library = Path(base_receipt["artifact"]["output"])
            previous = next(args.datasets / other / "approved-mask.tif" for other in SCENES if other != scene)
            results[scene] = dict(
                geometry_cells=check_grid(data, plan, arrays),
                placement=check_placement(root, data, plan, arrays, library, previous),
                delivery=check_delivery(root, args.compiler, arrays, plan, build_directory, base_receipt),
            )
            if args.native_executable:
                tiff_sha = results[scene]["placement"]["updated_sha256"]
                results[scene]["native_cli"] = check_native_cli(
                    root, data, plan, arrays, args.native_executable, args.native_executable_sha256, tiff_sha,
                )
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
