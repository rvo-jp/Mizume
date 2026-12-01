"""Independent COG readers and an output-grid oracle for the fixed scenes."""

from dataclasses import asdict
from hashlib import sha256
import json

from affine import Affine
import numpy as np
import rasterio
from rasterio.windows import Window as RasterioWindow
import tifffile

from .source import (
    APPROVED_CLASSES, BANDS, DN_OFFSET, EPSG, NODATA, OFFSET, ORIGIN, RangeInput, SCALE,
    SCENES, TILE_SIDE, asset, read_regular_file,
)

BYTES_PER_ASSET = 32 * 1024 * 1024
PIXEL_IS_AREA = 1
PROJECTED = 1
METERS = 9001
TIFF_GDAL_NODATA = 42113
DTYPES = {"B04": np.dtype("uint16"), "B08": np.dtype("uint16"), "SCL": np.dtype("uint8")}


def _require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _spacing(band):
    return 20 if band == "SCL" else 10


def _size(band):
    return TILE_SIDE // 2 if band == "SCL" else TILE_SIDE


def _rasterio_window(stream, band, window):
    s = _spacing(band)
    transform = (s, 0, ORIGIN[0], 0, -s, ORIGIN[1])
    with rasterio.Env(GDAL_PAM_ENABLED=False, GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
        with rasterio.open(stream.name, opener=stream.reopen) as source:
            _require(source.count == 1 and source.shape == (_size(band),) * 2
                     and np.dtype(source.dtypes[0]) == DTYPES[band] and source.nodata == 0
                     and source.crs is not None and source.crs.to_epsg() == EPSG
                     and tuple(source.transform)[:6] == transform,
                     f"unexpected GDAL grid for {band}")
            # The STAC Items carry the calibration. GDAL returns raw stored samples.
            _require(source.scales == (1.0,) and source.offsets == (0.0,),
                     f"unexpected in-file calibration for {band}")
            return source.read(1, window=RasterioWindow(window.x, window.y, window.width, window.height))


def _validate_tiff_grid(page, shape, dtype, spacing, origin, nodata):
    geotiff = page.geotiff_tags or {}
    _require(page.shape == shape and page.dtype == dtype and page.samplesperpixel == 1,
             "wrong TIFF dimensions or sample layout")
    _require(geotiff.get("GTModelTypeGeoKey") == PROJECTED
             and geotiff.get("GTRasterTypeGeoKey") == PIXEL_IS_AREA
             and geotiff.get("ProjectedCSTypeGeoKey") == EPSG
             and geotiff.get("ProjLinearUnitsGeoKey", METERS) == METERS
             and tuple(geotiff.get("ModelPixelScale", ())) == (spacing, spacing, 0)
             and tuple(geotiff.get("ModelTiepoint", ())) == (0, 0, 0, *origin, 0)
             and 34264 not in page.tags,
             "wrong TIFF coordinate system, pixel scale, or origin")
    flag = page.tags.get(TIFF_GDAL_NODATA)
    _require(flag is not None and str(flag.value) == str(nodata), "wrong TIFF NoData value")


def _tiff_window(stream, band, window):
    with tifffile.TiffFile(stream) as src:
        page = src.pages[0]
        _validate_tiff_grid(page, (_size(band),) * 2, DTYPES[band], _spacing(band), ORIGIN, 0)
        columns, rows = page.tilewidth, page.tilelength
        _require(page.is_tiled and 0 < columns <= 1024 and 0 < rows <= 1024, "unexpected source tiles")
        tiles_across = (page.imagewidth + columns - 1) // columns
        x_end, y_end = window.x + window.width, window.y + window.height
        result = np.empty((window.height, window.width), dtype=DTYPES[band])
        for row in range(window.y // rows, (y_end - 1) // rows + 1):
            for col in range(window.x // columns, (x_end - 1) // columns + 1):
                number = row * tiles_across + col
                stream.seek(page.dataoffsets[number])
                segment = stream.read(page.databytecounts[number])
                group, index, _ = page.decode(segment, number)
                _require(group is not None and group.shape == (1, rows, columns, 1)
                         and tuple(index) == (0, 0, row * rows, col * columns, 0),
                         f"unexpected decoded geometry for {band} tile {number}")
                yy, xx = row * rows, col * columns
                left, top = max(window.x, xx), max(window.y, yy)
                right, bottom = min(x_end, xx + columns), min(y_end, yy + rows)
                result[top - window.y:bottom - window.y, left - window.x:right - window.x] = (
                    group[0, top - yy:bottom - yy, left - xx:right - xx, 0]
                )
        return result


def read_stac(path, scene):
    item_bytes = read_regular_file(path, 1024 * 1024)
    item = json.loads(item_bytes)
    prop = item["properties"]
    _require(item["id"] == scene and item["collection"] == "sentinel-2-l2a"
             and prop["proj:epsg"] == EPSG and prop["s2:processing_baseline"] == "05.11",
             "unexpected STAC item")
    _require(prop["datetime"][:10].replace("-", "") == scene.split("_")[2], "unexpected sensing date")
    for band, spec, key in zip(BANDS, SCENES[scene], ("red", "nir", "scl")):
        descriptor = item["assets"][key]
        h = _spacing(band)
        attrs, = descriptor["raster:bands"]
        _require(descriptor["href"] == asset(scene, band, *spec).url
                 and descriptor["proj:shape"] == [_size(band)] * 2
                 and descriptor["proj:transform"] == [h, 0, ORIGIN[0], 0, -h, ORIGIN[1]]
                 and attrs["nodata"] == 0 and attrs["spatial_resolution"] == h
                 and attrs["data_type"] == DTYPES[band].name
                 and (attrs.get("scale"), attrs.get("offset")) == (
                     (None, None) if band == "SCL" else (SCALE, OFFSET)),
                 f"unexpected STAC contract for {band}")
    return sha256(item_bytes).hexdigest()


def read_bands(scene, window, method, *, snapshot=None, approval=None):
    window.validate()
    reader = {"gdal": _rasterio_window, "tifffile": _tiff_window}[method]
    bands, receipts = [], {}
    for band, spec in zip(BANDS, SCENES[scene]):
        source = asset(scene, band, *spec)
        with RangeInput(source, BYTES_PER_ASSET, offline=approval is not None) as stream:
            if approval is not None:
                _require(snapshot is not None and approval[band]["source"] == asdict(source),
                         "approved source does not describe the fixed asset")
                stream.load_approved(snapshot / band, approval[band]["ranges"])
            values = reader(stream, band, window.for_band(band))
            expected_size = window.for_band(band)
            _require(values.shape == (expected_size.height, expected_size.width),
                     f"reader returned partial grid for {band}")
            if band == "SCL":
                values = np.repeat(np.repeat(values, 2, axis=0), 2, axis=1)
            values = np.ascontiguousarray(values, dtype=np.uint8 if band == "SCL" else "<u2")
            bands.append(values)
            if snapshot is not None and approval is None:
                stream.save_received(snapshot / band)
            receipts[band] = dict(source=asdict(source), window_source_bytes=stream.received,
                                  network_body_bytes=0 if approval is not None else stream.received,
                                  ranges=stream.ranges, pixels_sha256=sha256(values.tobytes()).hexdigest())
    return tuple(bands), receipts


def expected_mask(bands):
    raw_red, raw_nir, classes = bands
    red = raw_red.astype(np.int64) - DN_OFFSET
    nir = raw_nir.astype(np.int64) - DN_OFFSET
    denominator = red + nir
    valid = np.isin(classes, APPROVED_CLASSES) & (red >= 0) & (nir >= 0) & (denominator > 0)
    result = np.full(red.shape, NODATA, dtype=np.uint8)
    result[valid] = np.divide((nir - red)[valid], denominator[valid]) >= 0.3
    return result


def write_mask(path, window, mask, *, pixel_origin_shift=0, nodata=NODATA, contiguous=False):
    transform = Affine(*window.transform)
    if pixel_origin_shift:
        transform = transform * Affine.translation(pixel_origin_shift, 0)
    options = (dict(compress="none", blockysize=window.height, bigtiff="NO", endianness="LITTLE")
               if contiguous else dict(compress="deflate"))
    with rasterio.Env(GDAL_PAM_ENABLED=False):
        with rasterio.open(path, "w", driver="GTiff", width=window.width, height=window.height,
                           count=1, dtype="uint8", crs=f"EPSG:{EPSG}", transform=transform,
                           nodata=nodata, **options) as dst:
            dst.write(mask, 1)


def verify_mask(path, window, expected_sha256):
    # TIFF parsing here never consults GDAL's result, .aux.xml, or any other sidecar.
    with tifffile.TiffFile(path) as output:
        _require(len(output.pages) == 1, "unexpected number of mask directories")
        page = output.pages[0]
        expected_origin = window.transform[2], window.transform[5]
        _validate_tiff_grid(page, (window.height, window.width), np.dtype("uint8"), 10, expected_origin, NODATA)
        _require(page.photometric == 1, "unexpected photometric interpretation for categorical cells")
        cells = page.asarray()
        _require(sha256(cells.tobytes()).hexdigest() == expected_sha256,
                 "published cells differ from the independent oracle")
        return {str(value): int(np.count_nonzero(cells == value)) for value in (0, 1, NODATA)}
