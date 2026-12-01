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

Use v0.5.0 Mizume, Clang, the pinned prior research commit (fetch
`research/pmtiles-directory-provider` locally), and the official zlib
1.3.2 checkout at `da607da739fa6047df13e66a2af6b8bec7c2a498` with
a position-independent static `libz.a`. Use a new work directory.

```sh
python3 -m benchmarks.files.pmtiles_graph_directory.construction \
  "$mizume" "$zlib_source" "$work"
MIZUME_NATIVE_ARCHIVES="$work/archives" \
python3 -m benchmarks.files.pmtiles_graph_directory.verify \
  "$mizume" "$work/select-pmtiles" "$png_export" "$pmtiles" \
  "$sparse_terrain" "$boston" "$range_manifest"
```

Use the [earlier Terrarium capture](https://github.com/rvo-jp/Mizume/tree/d3e124cca6ba9c01966280cc4ad6335edb305bd9/benchmarks/files/positioned#pmtiles)
and its manifest. Build [png-export](../../../apps/png-export/README.md)
with the same compiler. The Boston crop and the official
`pmtiles` v1.31.2 version are specified by the earlier PMTiles workflow.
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

Use the selector built in [Reproduce](#reproduce), `png-export` and
Mizume v0.6.0. The coordinate selector changes only the CLI entry and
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
  "$boston" "$destination" 9 154 189
```

The parent command requires Python 3 and the two trusted native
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
