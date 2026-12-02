# Audit binary64 amounts in the SQLite shell
<!-- authority: agent -->

The SQLite driver calls `audit_cents` during a query after loading a trusted
extension. The C adapter distinguishes the argument's SQLite storage
class before extraction. It passes the exact REAL bits through the generated
C ABI and returns a SQLite signed64 integer. NULL passes through as NULL.
An integer, text, blob, nonfinite REAL or signed64 overflow raises a SQL error.
This contract observes the value presented by SQLite. SQLite can turn a bound
NaN into NULL or apply column affinity before the callback.

The same SQLite shell, C adapter, query and report writer run against either
the Mizume rule or the Clang C++ rule. The stored binary64 rational is rounded
to the nearest cent with half-to-even ties. The adapter registers this as a
deterministic direct-only SQL function. Use approved extension files and run
the query from the application, outside persisted schema expressions.
[SQLite extension loading](https://www.sqlite.org/loadext.html) ·
[SQL function definition](https://www.sqlite.org/c3ref/create_function.html) ·
[SQLite types and value extraction](https://www.sqlite.org/c3ref/value_blob.html)

Use the public Mizume v0.11.0 compiler, Clang, SQLite 3.44 or later for
the verifier's ordered aggregate tests, and matching SQLite development headers. The builder verifies 41 retained conditions in the
numeric graph before linking. The C++ control uses the same
rounding rule as the previous Parquet comparison. The SQLite host is
separate from the compiler and both implementations.

```sh
python3 -m benchmarks.native.sqlite_cents_extension.build "$mizume" "$work" \
  --sqlite-headers "$sqlite_include_directory"
sqlite3 -batch -bail :memory: \
  -cmd ".load \"$work/auditcents-mizume.dylib\" sqlite3_auditcents_init" \
  'SELECT audit_cents(2.675), audit_cents(-2.675), audit_cents(0.125);'
```

Use the `.so` extension on GNU/Linux. The example returns `267|-267|12`.
The two filenames expose the same SQL names on separate connections.
The test does not install an extension or alter the host SQLite shell.

To verify the two approved NYC TLC months, use Python 3.13, PyArrow 24.0.0
and DuckDB 1.4.3. Put both files into the directory described in the
[Parquet study](../parquet_cents/README.md#hand-off-the-input-identity-and-report-together).

```sh
python3 -m benchmarks.native.sqlite_cents_extension.verify "$(command -v sqlite3)" \
  "$work/auditcents-mizume.dylib" "$work/auditcents-cpp.dylib" "$parquet_inputs"
```

The verifier loads selected Parquet columns into a private SQLite database
without numeric affinity on the amount column. It independently reads
the Parquet originals with DuckDB and computes expectations using Python
integer ratios. Both extensions produce a grouped report and answer an
ad hoc refund query that uses the same database. The publication test keeps
the old report if SQLite fails after returning rows. It also exercises
type errors, a direct-only schema use and SQLite's signed64 SUM overflow.
`audit_sum_cents(INTEGER)` accumulates in signed128 and narrows only on
completion. SQLite owns the per-group state during the query. At most
`INT64_MAX` non-NULL terms are accepted per group, so every partial sum is
within signed128. NULL inputs are skipped, and an empty or all-NULL group
returns NULL. A final value outside signed64 is a SQL error. Both
implementations exercise positive and negative partial sums outside signed64,
permutations, endpoints, separate groups, and a late failing aggregate after
a prior row has reached the shell. The built-in SQLite `sum` demonstrates
order-dependent intermediate overflow. When available, `decimal_sum` is an
independent existing control for the exact result. The report output
operation is in the trusted host's verifier.
[SQLite aggregate state](https://www.sqlite.org/c3ref/aggregate_context.html) ·
[SQLite aggregate functions](https://www.sqlite.org/lang_aggfunc.html)

## Read through two revisions at the same time

Build the [scalar-only revision](https://github.com/rvo-jp/Mizume/tree/2a1b3661/benchmarks/native/sqlite_cents_extension)
in a separate work directory. Use the same SQLite engine to continue an open
query on its connection while a second connection loads the aggregate
revision. The test compares the original SQL on both connections and after
reopening the database. The new aggregate is visible only on connections
that explicitly load it.

```sh
python3 -m benchmarks.native.sqlite_cents_extension.revisions \
  "$old_work/auditcents-mizume.dylib" "$work/auditcents-mizume.dylib"
```

## Compare direct reading with an indexed cache

```sh
python3 -m benchmarks.native.sqlite_cents_extension.scan_cost \
  "$work/auditcents-mizume.dylib" "$parquet_inputs"
```

The comparison measures an approved source hash, Arrow import into a private
SQLite database, two covering indexes, and repeated queries separately.
DuckDB reads and filters each Parquet input directly, and the independent
Python reference computes exact cents from the selected amounts. Both paths
return the same row counts and cents for the refund query and one selected
hour. Each query gets a warm-up followed by seven alternating runs with
the connections already open. The metadata totals describe projected
compressed columns and the groups the filters can exclude. They do not
measure transport reads or the cost of a native DuckDB rounding extension.
