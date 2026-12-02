# Properties from one gzip MVT tile in PMTiles
<!-- authority: agent -->

This experiment issues a typed PMTiles range planner through Mizume v0.10.0 and uses vtzero to read one named attribute on a selected vector layer. The host reads one local file descriptor or one approved HTTPS representation. It checks the compressed tile SHA-256, requires one complete bounded gzip stream, waits for the decoder, checks the requested property kind if supplied, and atomically publishes a JSON Lines report.

The MVT profile uses gzip directories and gzip vector tiles. It retains the 128 KiB compressed directory limit, with the root inside the initial 16 KiB, and permits 512 KiB after directory decompression. Three following directory reads are allowed. Compressed and expanded tiles are each bounded at 2 MiB. The JSON Lines report is bounded at 4 MiB. The PNG planner keeps its original limits and header. [PMTiles v3](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md)

Each feature has its original zero-based ordinal, an optional exact decimal ID, and the requested property or null. Integer kinds retain exact decimal strings and float kinds retain their IEEE bits. A property of the wrong kind is refused if the caller supplies \`--kind\`. vtzero resolves keys and values within the feature's layer. Only MVT version 2 with explicit name, extent, and version is accepted. The selected layer accepts at most one packed tags field per feature. Other Protobuf encodings of repeated tags are refused explicitly. The report verifies the selected attribute and its dictionary references. Geometry commands and other layers' feature contents are outside the observation. [MVT 2.1](https://github.com/mapbox/vector-tile-spec/blob/master/2.1/README.md) · [Protobuf repeated fields](https://protobuf.dev/programming-guides/encoding/#repeated-elements)

Use a locally trusted planner and decoder, and keep the file names stable during selection and publication. The filesystem gate checks that the output is a new name or a regular file and will not replace a known program input through an alias. The HTTPS gate uses curl 8.4 or later. A caller must approve the URL, strong ETag, and total length together. [Public compiler](https://github.com/rvo-jp/Mizume/releases/tag/v0.10.0)

Pin vtzero to \`c86e378d466950337f203e2dd5ee6aa743cabb3c\` and protozero to \`f379578a3f7c8162aac0ac31c2696de09a5b5f93\`. Use Python 3.13. The independent checks use \`mapbox-vector-tile==2.2.0\`, \`protobuf==6.33.6\` and \`pmtiles==3.7.0\`. From the repository root:

\`\`\`sh
python3 -m benchmarks.files.pmtiles_graph_directory.range_exports "$mizume" "$ranges" --vector
python3 -m benchmarks.files.pmtiles_graph_directory.range_exports "$mizume" "$png_ranges"
clang++ -std=c++20 -O2 -Wall -Wextra -Werror -I"$vtzero/include" -I"$protozero/include" \
  benchmarks/files/pmtiles_vector_properties/attributes.cpp -o "$decoder"
python3 -m benchmarks.files.pmtiles_vector_properties.prove \
  "$ranges/pmtiles-mvt-ranges.dylib" "$decoder" "$scratch" \
  --png-library "$png_ranges/pmtiles-ranges.dylib"
python3 -m benchmarks.files.pmtiles_vector_properties.real \
  "$ranges/pmtiles-mvt-ranges.dylib" "$decoder" "$zcta_archive" "$real_scratch" --basemap
\`\`\`

On Linux use \`.so\` instead of \`.dylib\`. Each working directory must be new. The synthetic cases include two layers sharing dictionary indices, incomplete and unsupported encodings, exact integer endpoints, and failure after partial processing. The local real input is the public ZCTA demo. The optional remote test selects three attributes from an OpenStreetMap-derived Boston tile in Protomaps's 2026-12-01 build. Daily builds expire, so the portable synthetic checks and local ZCTA checks can be replayed independently of that URL. [ZCTA download](https://r2-public.protomaps.com/protomaps-sample-datasets/cb_2018_us_zcta510_500k.pmtiles) · [Protomaps basemap and attribution](https://docs.protomaps.com/basemaps/downloads) · [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)
