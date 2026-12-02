# Properties from one gzip MVT tile in PMTiles
<!-- authority: agent -->

This experiment issues a typed PMTiles range planner through Mizume v0.10.0 and uses vtzero to read one named attribute on a selected vector layer. The host reads one local file descriptor or one approved HTTPS representation. It checks the compressed tile SHA-256, requires one complete bounded gzip stream, waits for the decoder, checks the requested property kind if supplied, and atomically publishes a JSON Lines report.

The MVT profile uses gzip directories and gzip vector tiles. It retains the 128 KiB compressed directory limit, with the root inside the initial 16 KiB, and permits 512 KiB after directory decompression. Three following directory reads are allowed. Compressed and expanded tiles are each bounded at 2 MiB. The JSON Lines report is bounded at 4 MiB. The PNG planner keeps its original limits and header. [PMTiles v3](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md)

Each feature has its original zero-based ordinal, an optional exact decimal ID, and the requested property or null. Integer kinds retain exact decimal strings and float kinds retain their IEEE bits. A property of the wrong kind is refused if the caller supplies `--kind`. vtzero resolves keys and values within the feature's layer. Only MVT version 2 with explicit name, extent, and version is accepted. The selected layer accepts at most one packed tags field per feature. Other Protobuf encodings of repeated tags are refused explicitly. The report verifies the selected attribute and its dictionary references. Geometry commands and other layers' feature contents are outside the observation. [MVT 2.1](https://github.com/mapbox/vector-tile-spec/blob/master/2.1/README.md) · [Protobuf repeated fields](https://protobuf.dev/programming-guides/encoding/#repeated-elements)

Use a locally trusted planner and decoder, and keep the file names stable during selection and publication. The filesystem gate checks that the output is a new name or a regular file and will not replace a known program input through an alias. The HTTPS gate uses curl 8.4 or later. A caller must approve the URL, strong ETag, and total length together. [Public compiler](https://github.com/rvo-jp/Mizume/releases/tag/v0.10.0)

Pin vtzero to `c86e378d466950337f203e2dd5ee6aa743cabb3c` and protozero to `f379578a3f7c8162aac0ac31c2696de09a5b5f93`. Use Python 3.13. The independent checks use `mapbox-vector-tile==2.2.0`, `protobuf==6.33.6` and `pmtiles==3.7.0`. From the repository root:

```sh
python3 -m benchmarks.files.pmtiles_graph_directory.range_exports "$mizume" "$ranges" --vector
python3 -m benchmarks.files.pmtiles_graph_directory.range_exports "$mizume" "$png_ranges"
clang++ -std=c++20 -O2 -Wall -Wextra -Werror -I"$vtzero/include" -I"$protozero/include" \
  benchmarks/files/pmtiles_vector_properties/attributes.cpp -o "$decoder"
python3 -m benchmarks.files.pmtiles_vector_properties.prove \
  "$ranges/pmtiles-mvt-ranges.dylib" "$decoder" "$scratch" \
  --png-library "$png_ranges/pmtiles-ranges.dylib"
python3 -m benchmarks.files.pmtiles_vector_properties.real \
  "$ranges/pmtiles-mvt-ranges.dylib" "$decoder" "$zcta_archive" "$real_scratch" --basemap
```

On Linux use `.so` instead of `.dylib`. Each working directory must be new. The synthetic cases include two layers sharing dictionary indices, incomplete and unsupported encodings, exact integer endpoints, and failure after partial processing. The local real input is the public ZCTA demo. The optional remote test selects three attributes from an OpenStreetMap-derived Boston tile in Protomaps's 2026-12-01 build. Daily builds expire, so the portable synthetic checks and local ZCTA checks can be replayed independently of that URL. [ZCTA download](https://r2-public.protomaps.com/protomaps-sample-datasets/cb_2018_us_zcta510_500k.pmtiles) · [Protomaps basemap and attribution](https://docs.protomaps.com/basemaps/downloads) · [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)

## Standalone native executable

Use the [v0.10.1 compiler](https://github.com/rvo-jp/Mizume/releases/tag/v0.10.1) and fetch Git tag `v0.10.0` for the approved standard modules and zlib dependency. Publish the shared range and approval modules first. The HTTPS build links its emitted archive and header. The local CLI imports the modules by name with the three module pins from the same saved graph. Before issuing the binary the compiler checks the attribute header, eight retained executable cases, and the file read bound. The local executable reads only the selected header, up to four compressed directories and the selected tile, with a 2,621,567-byte total limit. It validates the approved compressed tile SHA-256 before decompression and uses the existing checked save operation once, after the input is closed and the report has passed UTF-8 validation.

Create an approved archive with the same pinned vtzero and protozero headers. The recorded arm64 archives use Apple Clang 21 with SDK 26.5 and Debian 12.15 Clang 16 with GNU ar 2.40. For the corresponding operating system, run the indicated archive command.

```sh
clang++ -std=c++20 -O2 -Wall -Wextra -Werror -fPIC -DMIZUME_ATTRIBUTE_ARCHIVE \
  -I"$vtzero/include" -I"$protozero/include" -c \
  benchmarks/files/pmtiles_vector_properties/attributes.cpp -o "$work/attributes.o"
# macOS
xcrun libtool -static -D -o "$work/attributes.a" "$work/attributes.o"
# GNU/Linux
ar rcsD "$work/attributes.a" "$work/attributes.o"
```

Use the approved target-to-SHA-256 mapping in the [experiment record](https://github.com/rvo-jp/Mizume/blob/main/docs/measurements/positioned-file-input/mvt-native/results.json), copy the matching archive to `<sha256>.a`, and place it with the pinned zlib archive bundled with `pmtiles-tile`. Set `MIZUME_NATIVE_ARCHIVES` to that directory. Use a new build and test directory for each command and the Python dependencies above.

```sh
python3 -m benchmarks.files.pmtiles_vector_https_native.build "$mizume" "$plan"
python3 -m benchmarks.files.pmtiles_vector_https_native.local \
  "$mizume" "$pins_json" benchmarks/files/pmtiles_vector_properties/attributes.h "$plan" "$application"
"$application/pmtiles-vector-properties" "$zcta_archive" report.jsonl \
  7 38 48 "$approved_compressed_tile_sha256" zcta ZCTA5CE10 string
python3 -m benchmarks.files.pmtiles_vector_properties.prove_native \
  "$application/pmtiles-vector-properties" "$zcta_archive" "$proof"
```

Use `any` to accept every supported property kind. The executable uses system C++ libraries at run time. The C++ archive receives only memory ranges and writes to the supplied report buffer. The SPG controls the file reads and the output path. This is a trusted foreign call. Keep names and contents of local inputs stable during a run. Output replacement is atomic in the destination directory.

Pass `--basemap-capture` to grade the additional Boston attributes using the three saved ranges named in `prove_native.py`. With the same ranges and archive, `prove_embedded` checks a C++ caller that links either a Mizume object or a static archive, with the associated C header from the same graph snapshot.

```sh
python3 -m benchmarks.files.pmtiles_vector_properties.prove_embedded \
  "$mizume" "$work/attributes.a" "$basemap_capture" "$embedded_proof"
```

The embedding comparison grades the planner and decoder separately with already prepared bytes. The selected range is checked against the PMTiles reader. The caller supplies the matching tile bytes for the decoder. End-to-end file validation and publication are covered by the standalone and separate-process applications.
