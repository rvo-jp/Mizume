# SQLite signed-value boundary experiment
<!-- authority: agent -->

Compare the v0.10.0 byte-transport reader, a C decimal renderer that keeps the value opaque to the graph, and the experimental graph-level signed type. All three use the same pinned SQLite archive. The control checks the column storage class before SQLite can convert it. The fixture contains two verified NYC TLC monthly totals, the first negative total in each corresponding input, signed endpoints, and four non-integer storage classes.

Build this checkout with `cargo build --locked`. Obtain the published v0.10.0 compiler for this host and extract SQLite 3.54.1 amalgamation into a directory. Download the two pinned NYC TLC Parquet files from the monthly handoff experiment as `2024-12.parquet` and `2025-01.parquet`. Run from the repository root with Python 3.13, PyArrow, Clang and `ar`. The working directory must be new. [Published compiler](https://github.com/rvo-jp/Mizume/releases/tag/v0.10.0) · [SQLite](https://www.sqlite.org/download.html) · [Monthly input identities and verified totals](../../../docs/measurements/arrow-batch-lifetime/parquet-monthly-handoff.json)

```sh
PYTHONPATH="$PWD" python3 -m benchmarks.native.sqlite_signed_boundary.reproduce \
    "$published_compiler" "$experimental_compiler" "$sqlite_amalgamation" \
    "$parquet_directory" "$scratch"
```

The CLI readers retain three acceptance inputs each and are compared against a C control on all 12 rows. A second SPG publishes an independently called C library. It passes signed values through SQLite bind/read and compares them inside Mizume. The host checks all 121 ordered pairs of eleven integers. The experiment also checks that an implicit conversion to `size` cannot publish an artifact and that seven invalid wire values cannot create a graph.

The prototype uses a canonical decimal string for each `i64` literal or example. Its C signature is declared as `int64_t`. The adapters handle SQLite's own `sqlite3_int64` typedef, which can differ from the C type of `int64_t` on GNU/Linux. The packing check verifies that a retained signed input and output survive conversion to a record through the normal edit API. [SQLite's typedef](https://www.sqlite.org/c3ref/int64.html)
