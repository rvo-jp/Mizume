# Select PNG tiles with a structural PMTiles directory reader
<!-- authority: agent -->

This trial reuses the [earlier file workflow](https://github.com/rvo-jp/Mizume/tree/9c714dee20e07400a8e425836beaf236b8d88ee2/benchmarks/files/pmtiles_directory).
It builds a native `select-pmtiles INPUT STAGING_PATH TILE_ID` with the
same positioned file reader. Header parsing, directory decisions, and
section-relative bounds are in the SPG. The only native import is the
earlier bounded inflater, built against zlib 1.3.2. Its C prototype is
checked against the compiler-generated declaration before final delivery.

The selected profile is v3, gzip directories, and PNG tile bytes
with no tile compression. Each visited directory is at most 128 KiB
both compressed and expanded. It may point through a chain of at most
four directories. The selector imports the checked unsigned LEB128
module also used by the Parquet trial. It accepts bounded non-shortest
representations, as in the previous C and Go readers. The format's
four packed columns can be relocated and scanned with a fixed number
of cursors. No per-entry table is allocated. Tile IDs are bounded to
the Go-compatible zoom 0–31 range. The entire visited directory must
decode, and each entry's referenced byte range must fit its declared
leaf or tile section. Explicit backward or repeated offsets are
allowed for deduplicated blobs. Overlapping tile-ID run intervals are
rejected. [PMTiles v3 rules](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md#4-directories).

Use the linked file checker to validate the extracted PNG in a private
stage before replacing the user destination. The retained old effects
test still refuses a Kernel-only deferred-publication claim because
the inflater's effects are external. The trial checks only the
visited directories and the requested tile. It does not validate the
physical separation of all archive sections, the leaf key ranges
across levels, unvisited data or the full archive.

## Reproduce

Use a checkout of `research/pmtiles-native-coordinate`, Python 3.10 or
later, Clang, a C/C++ linker, and the platform's static archive tool.
For validation, set `mizume` and `pmtiles` to the absolute paths of the
programs from the verified [Mizume v0.6.0 release](https://github.com/rvo-jp/Mizume/releases/tag/v0.6.0)
and [go-pmtiles v1.31.2 release](https://github.com/protomaps/go-pmtiles/releases/tag/v1.31.2).
The GNU/Linux replay used GCC 14.2.0 for zlib, Clang 19.1.7 for the
adapter and native programs, and GNU ar 2.44. macOS uses Apple Clang
and libtool.

```sh
git fetch origin research/pmtiles-directory-provider research/file-range-controls
scratch=$(mktemp -d)
zlib_source="$scratch/zlib"
work="$scratch/selector"
coordinate_work="$scratch/coordinate"
png_work="$scratch/png"
mkdir "$zlib_source" "$png_work" "$scratch/fixtures"
curl -fLsS https://codeload.github.com/madler/zlib/tar.gz/da607da739fa6047df13e66a2af6b8bec7c2a498 \
  | tar -xz --strip-components 1 -C "$zlib_source"
(
  cd "$zlib_source"
  CFLAGS='-O2 -fPIC' ./configure --static
  make libz.a
)
python3 -m benchmarks.files.pmtiles_graph_directory.construction \
  "$mizume" "$zlib_source" "$work"

cp apps/png-export/export.component.json stdlib/io.spg.json stdlib/png_scan.spg.json "$png_work/"
(
  cd "$png_work"
  "$mizume" call export.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"export.component.json"}],"output":"png-export","receipt":"summary"}'
)
png_export="$png_work/png-export"
```

For comparison, obtain the Boston crop and the sparse Terrarium fixture
from the same public source. The capture checks three ranges totalling
104,627 bytes at one ETag and leaves the rest sparse.

```sh
git show d3e124cca6ba9c01966280cc4ad6335edb305bd9:benchmarks/files/positioned/capture_sparse_pmtiles.py \
  > "$scratch/capture.py"
(
  cd "$scratch/fixtures"
  python3 "$scratch/capture.py" > terrain.json
  "$pmtiles" extract \
    https://r2-public.protomaps.com/protomaps-sample-datasets/terrarium_z9.pmtiles \
    boston-z9.pmtiles --minzoom=9 --maxzoom=9 \
    --bbox=-71.12,42.31,-71.03,42.39 --download-threads=1 --overfetch=0
)
sparse_terrain="$scratch/fixtures/terrarium-partial.pmtiles"
range_manifest="$scratch/fixtures/terrain.json"
boston="$scratch/fixtures/boston-z9.pmtiles"
```

The Boston archive SHA-256 is
`8e48cc0998f78e14419f97e97317f68e1c4c3fbe9b650471b9142271e1878821`.

```sh
MIZUME_NATIVE_ARCHIVES="$work/archives" \
python3 -m benchmarks.files.pmtiles_graph_directory.verify \
  "$mizume" "$work/select-pmtiles" "$png_export" "$pmtiles" \
  "$sparse_terrain" "$boston" "$range_manifest"
```

If built, pass the previous C selector as `--c-selector "$c_selector"`.
The independent contrast supplies a file whose requested tile is a
valid PNG but a later entry is outside the tile section. The previous
selector publishes it and the candidate retains the existing result.

## Verify process completion before replacing the destination

```sh
python3 -m benchmarks.files.pmtiles_graph_directory.publication \
  "$work/select-pmtiles" "$png_export" "$pmtiles" "$sparse_terrain" "$boston"
```

The comparison holds the PMTiles selector and PNG checker fixed. It checks
both staged and direct publication against the official PNGs. Two
controlled processes then fail after writing a complete PNG or after
the actual PNG checker exits successfully. A stream built from the
official Boston PNG exercises both exit conditions with a private
destination. It also confirms that streaming a complete PNG directly to
the destination can replace it despite upstream failure. The parent
replaces the final destination only after both processes report success.
The existing selector takes a named output. The private directory keeps
intermediate output away from the final destination for cooperating
processes.

## Extract a tile with Z X Y

Use the programs built in [Reproduce](#reproduce). The coordinate entry
keeps the same archive, directory, and PNG rules. It uses the standard
unsigned decimal parser and checks `0 <= Z <= 31` and `X,Y < 2^Z` before
opening the archive. The SPG function computes the Hilbert index by
turning the remaining part of each quadrant, using integer comparisons,
addition, multiplication, subtraction and logical right shift.
[TileID rules](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md#tileid)

```sh
MIZUME_NATIVE_ARCHIVES="$work/archives" \
python3 -m benchmarks.files.pmtiles_graph_directory.coordinate_selector \
  "$mizume" "$work" "$coordinate_work"

python3 -m benchmarks.files.pmtiles_graph_directory.extract_png \
  --selector "$coordinate_work/select-pmtiles" --png-export "$png_export" \
  "$boston" "$scratch/tile.png" 9 154 189
```

The parent command requires Python 3.10 or later and the two trusted native
executables. Use a writable destination directory and a different file
for the output. An existing output must be a regular file and must
not be a symlink or share the input's inode. The workflow uses private
intermediates in the destination directory and replaces the output only
after both native processes succeed. Use stable input and destination
paths during execution. This check does not lock files against other
writers or provide power-loss durability.

```sh
python3 -m benchmarks.files.pmtiles_graph_directory.coordinates "$mizume"
python3 -m benchmarks.files.pmtiles_graph_directory.verify_extract \
  "$coordinate_work/select-pmtiles" "$png_export" "$pmtiles" "$sparse_terrain" "$boston"
```

The first comparison calls the published native function using an
inverse traversal as the reference, exhaustively through zoom 7 and
using sampled positions through zoom 31. The second runs the parent
command on both public archive fixtures and checks that rejected
coordinates, corrupt data, late process failures, and invalid
destinations preserve the old output.

## Read one approved HTTPS representation directly

The range provider takes a URL, strong ETag and total length obtained
by the consumer. It asks curl 8.4 or later to cap each response body and
uses the remaining time from a single transfer deadline. Each request
uses `If-Match` and asks for the identity representation. It accepts
only a `206` response with one matching tag, exact `Content-Range`
and exact `Content-Length`. The client's configured TLS trust and
proxy settings apply. The header and root fit in the first 16 KiB.
At most three leaf windows of 128 KiB and one PNG of 2 MiB can follow.
The transfer budget includes prefetch bytes and reserves the requested
length before starting a range. [PMTiles v3](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md#2-overview) · [HTTP conditional requests](https://www.rfc-editor.org/rfc/rfc9110.html#name-if-match) · [curl transfer caps](https://curl.se/docs/manpage.html#--max-filesize)

Mizume produces a library for coordinates and the range plan. The
header and directory checks return typed records inside the library.
The plan owns the next range, depth, accepted response coordinates,
and terminal phase. Python supplies only the first-window policy,
verified compressed bytes and bounded gzip decoding. It no longer
interprets section fields or decides the traversal limit. The retained
C-facing state uses 80 bytes and depends on a trusted synchronous
caller, which binds the actual HTTPS response to the requested range.
The compiler checks the phase, response offset and compressed width
before applying the decoded directory. Treat the C ABI as a research
interface on the tested 64-bit targets.

The existing `png-export` validates the selected bytes in private
staging. The host checks the verified output against those exact bytes
before replacing the destination, and can also match a separately
approved PNG SHA-256 supplied through `--expected`. HTTP 412 raises a
distinct stale-approval error in Python and the CLI returns 65. The
consumer may retry from the first range using a newly approved
description. HTTPS range requests have a 15-second default deadline,
and the PNG checker has a separate 10-second limit.

Use the published [Mizume v0.8.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.8.0)
compiler, Python 3.10 or later, and the previously built `png_export`
and `pmtiles`. The local loopback replay uses the `openssl` command.
Run from the repository root.

```sh
python3 -m benchmarks.files.pmtiles_graph_directory.range_exports "$mizume" "$scratch/ranges"
range_library="$scratch/ranges/pmtiles-ranges.dylib"  # use .so on GNU/Linux

python3 -m benchmarks.files.pmtiles_graph_directory.extract_https \
  https://r2-public.protomaps.com/protomaps-sample-datasets/terrarium_z9.pmtiles \
  '"be1fc804b09a44928671424779b251e8-114"' 30543645671 "$scratch/terrain.png" 9 511 0 \
  --library "$range_library" --png-export "$png_export" \
  --expected 7209e9e1ac306e14ea9d172e5cd13306b794d779d4c1c5dfbe3d505c7cf40d46

python3 -m benchmarks.files.pmtiles_graph_directory.verify_https "$range_library" "$png_export" "$pmtiles"
```

The pinned Terrarium operation transfers 104,627 body bytes in three
ranges. The independent CLI fetches the same live coordinate. The
loopback origin checks late version and range changes, transfer and
directory bounds, and whether verification failures preserve the old
destination.

To check the same plan on an open local file, use the archive
coordinates and independent PNG hashes with the optional
`--local ARCHIVE Z X Y TILE_SHA256` argument. That path reads exactly
the 127-byte header, then uses the same absolute-range plan for the
root, leaf and tile. Local verification compares selected bytes
without publishing a PNG and uses a stable single input descriptor.

Both arm64 libraries passed 14 retained examples and the same 23
loopback conditions. The public Terrarium query matched Go over
HTTPS. The local checks read 55,759 bytes for Boston and 88,585
for Terrarium, with the same selected PNG hashes.
[Observed ranges and hashes](../../../docs/measurements/positioned-file-input/pmtiles-typed-range-plan.json)
