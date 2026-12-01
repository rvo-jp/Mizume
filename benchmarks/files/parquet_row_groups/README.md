# Inspect Parquet row groups without a page decoder
<!-- authority: agent -->

`parquet-row-groups INPUT OUTPUT` creates an NDJSON inventory for an
offline preflight. The output contains one line per row group in file
order, followed by a file summary. The fields are the raw wire version,
row count, row group count, and each group's row count and declared
uncompressed and compressed byte totals. Missing compressed size is
`null`; an explicit zero is a number. Use a distinct output path.
The command replaces the specified destination after a successful call.

```json
{"group":0,"rows":1048576,"uncompressed_bytes":28563095,"compressed_bytes":17825215}
{"version":2,"rows":3475226,"groups":4}
```

The example omits three group lines. All counts are integer values, so
a client expecting more than 53 bits must use an integer-capable JSON
reader. The graph starts with the [positioned envelope reader](../../../apps/parquet-footer/footer.component.json).
It opens one ordinary file and reads its four-byte magic, eight-byte
trailer and at most 8 MiB of Compact Protocol metadata. The parser
accepts raw metadata versions 1 and 2, scans known wire types, rejects
malformed lengths and duplicate projected fields, and skips unselected
fields within a 32-value nesting limit. Projected group count is capped
at 32,768. Zero groups are valid for a total of zero rows. The parser
requires the root STOP to coincide with the end, rejects the encryption
fields, and checks that the group row counts sum to the declared total
without signed64 overflow. A parse error returns 65 and a diagnostic,
retaining a prior inventory. Read and publication failures use the
existing positioned file conventions.

The measurements describe the declared quantities in the footer.
The procedure checks the schema and column lists' wire shape and
skips their contents. Encrypted footers and data pages are outside the
inventory profile. The tool neither verifies the report against the
page contents nor proves a bound on a decoder's memory from byte totals
alone. Use it on a published file that is unchanged while the CLI runs.
The file descriptor protects the read from a pathname replacement.
[Parquet field definitions](https://github.com/apache/parquet-format/blob/master/src/main/thrift/parquet.thrift) and
[Thrift compact protocol](https://github.com/apache/thrift/blob/master/doc/specs/thrift-compact-protocol.md).

## Reproduce

Use v0.5.0 Mizume with its native Clang support. Python constructs the
graph through typed structural edits. The resulting executable needs
neither Python nor Parquet decoder libraries.

```sh
python3 -m benchmarks.files.parquet_row_groups.construction "$mizume" "$work"
"$work/parquet-row-groups" "$input" "$report"
```

For independent comparison use PyArrow 24.0.0 and DuckDB 1.4.3.
Compare the raw version, footer size, file/group rows and optional
field presence with DuckDB and the byte values with Arrow C++.
DuckDB 1.4.3 exposes the compressed field's presence and Arrow C++
supplies the value. The synthetic fixtures isolate cursor and projection
rules without representing a full schema or valid data pages.
[DuckDB 1.4.3 field presence](https://github.com/duckdb/duckdb/blob/v1.4.3/extension/parquet/parquet_metadata.cpp#L377-L380).

```sh
arrow=$(python3 -c 'import pyarrow; print(pyarrow.get_library_dirs()[0])')
clang++ -std=c++20 -O3 -Wall -Wextra -Werror -isystem "$arrow/include" \
  benchmarks/files/parquet_row_groups/arrow_control.cpp "$arrow/libarrow.2400.dylib" \
  "$arrow/libparquet.2400.dylib" -Wl,-rpath,"$arrow" -o "$work/arrow-control"
python3 -m benchmarks.files.parquet_row_groups.verify \
  "$work/parquet-row-groups" "$work/arrow-control" "$jan" "$feb" "$corpus"/*.parquet
```

GNU/Linux uses `libarrow.so.2400` and `libparquet.so.2400` in that
command. Use the [NYC TLC January and February 2025 Yellow Taxi files](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)
and these [Apache Parquet corpus files](https://github.com/apache/parquet-testing/tree/0e00127a431f83388d38eebb22cf644d06e86a15/data):
`alltypes_plain.snappy.parquet`, `alltypes_tiny_pages_plain.parquet`,
`nested_maps.snappy.parquet` and `nested_structs.rust.parquet`.

## 共有モジュールの検証

この枝では [型付きULEB128モジュール](../../../stdlib/README.md#uleb128研究枝)をParquetと
[PMTiles](../pmtiles_graph_directory/README.md)で取り込む。Parquetは
`decoded` を採用し、PMTilesは `decoded` と `noncanonical` を
採用する。モジュールには別に検証する保存例11件がある。
利用側の発行条件は以前と同じ。

二つの試作の発行先と新しい試験作業先を指定する。

```sh
python3 -m benchmarks.files.parquet_row_groups.verify_shared_uleb \
  "$mizume" "$parquet_work" "$pmtiles_work" --upgrade-to "$upgrade_work"
```

モジュールピンを保ったまま列挙のコードを変更した対照は、どちらも
`module_snapshot_changed` で拒否される。正規の改訂では、既存の状態値を
使ってループを止めるようにし、重複したフラグを削除する。候補モジュールの
保存例を検証し、利用側の確定版と前後のピンを指定して `update_module`
と発行を実行する。新しい実行ファイルも各CLIの独立採点で検証できる。
