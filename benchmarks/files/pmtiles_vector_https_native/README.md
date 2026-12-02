# Single-process HTTPS projection from PMTiles
<!-- authority: agent -->

The client uses Mizume for the bounded PMTiles range plan, the compressed tile approval and UTF-8 validation. It links the generated C header and static archive from the same SPG snapshot. System libcurl handles direct HTTPS and keeps one connection across consecutive requests where the server allows it. System zlib handles bounded gzip decoding. The pinned vtzero/protozero adapter resolves one MVT attribute.

The caller approves the HTTPS URL, strong ETag, object size and compressed tile SHA-256. Each request carries `If-Match`. The client accepts one HTTP/1.1 or HTTP/1.0 206 response with matching representation fields and exact body length. It uses one transfer deadline and a cumulative accepted-body budget. Use libcurl 7.85 or later built with asynchronous name resolution. The published file is the report from a fully checked response. Use a regular destination or a new name in a directory held stable during the run. [libcurl connection accounting](https://curl.se/libcurl/c/CURLINFO_NUM_CONNECTS.html) · [Asynchronous name resolution](https://curl.se/libcurl/c/curl_version_info.html#features)

Build the fixed attribute archive using the [local vector instructions](../pmtiles_vector_properties/README.md#standalone-native-executable). Fetch the `v0.10.0` Git tag for the approved standard modules. Use the v0.10.1 compiler, Clang, and the libcurl and zlib development files. The planner emits a saved graph and three module pins used by the local CLI. The checks use the independent Python readers listed in the local vector instructions.

```sh
python3 -m benchmarks.files.pmtiles_vector_https_native.build "$mizume" "$plan"
clang++ -std=c++20 -O2 -I"$plan" -Ibenchmarks/files/pmtiles_vector_properties \
  benchmarks/files/pmtiles_vector_https_native/native.cpp \
  benchmarks/files/pmtiles_vector_https_native/range_transport.cpp \
  "$plan/pmtiles-http.a" "$attribute_archive" -lcurl -lz -o "$mvt_https"
"$mvt_https" https://r2-public.protomaps.com/protomaps-sample-datasets/cb_2018_us_zcta510_500k.pmtiles \
  '"49697fcebb04b92d843c8b3003cb83e5"' 20926494 report.jsonl 7 38 48 \
  c90cb1467c6ae6298a90c87f7fede591f986b7d9fc607e740651f8c379056734 zcta ZCTA5CE10 string
```

The loopback check uses three pinned ranges from the Boston tile, without copying the full archive. It grades the resulting report independently. With the same binary and response bytes, the server records one connection with reuse enabled and three when reuse is disabled. The fault controls cover the representation, response limits, an aggregate deadline, CRC, approval, UTF-8 and a write failure after successful decoding.

```sh
python3 -m benchmarks.files.pmtiles_vector_https_native.check "$mvt_https" "$captures" "$proof"
```

The client receipt counts accepted body bytes. TLS, headers and transport buffering are outside that count. It reports only after replacing the destination. Connection reuse accounts for the observed change in connection count, and can be implemented with either native or interpreted hosts.
