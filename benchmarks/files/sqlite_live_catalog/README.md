# Update a live stop catalog in a SQLite WAL database
<!-- authority: agent -->

`catalog-update DATABASE REQUEST_ID CURRENT_SHA256 NEW_SHA256 APPROVED_CATALOG`
uses a stable request ID and compares revisions by content SHA-256. All
three tokens are 64 lowercase hexadecimal digits. Reuse the ID and the
same approved document (at most 2 MiB) when retrying. The document holds
the source archive and member SHA-256 values and pairs of stop ID and
name. The independent verifier compares every stored field with the
original archives.

The trial uses a local UTF-8 WAL database initialized with
[`contract.FORMAT` and `contract.RECEIPT_SCHEMA`](contract.py). Apply the
receipt schema to an existing managed database before use. Readers still
use the original catalog and metadata tables. The SPG selects the
statements and the order of checks. The pinned C adapter opens the database, starts a write
transaction, prepares and binds SQL, and rolls back on scope exit if the
transaction has not been committed. The writer checks the current version
after taking its writer lock. An exact match in the receipt table returns
`applied`, even if a later request has changed the catalog. Reusing the
same ID with different pins returns 76. A new ID with an outdated current
digest returns 73. Each new success writes the catalog and one receipt
in the same transaction. The writer checks the staged catalog and the
receipt, commits, then writes its reply. An older read transaction
continues to see the previous version. [SQLite isolation](https://sqlite.org/isolation.html)

The test databases use the managed schema. Additional constraints can
reject an update. The experiment observes logical SQLite state, including
state available after a writer exits. Repeating an exact request leaves
the logical state unchanged and can still contend for the writer lock.
It returns the original outcome, so clients can retry after losing
stdout without treating a later catalog state as the result of the
request. Keep the receipt rows for as long as the corresponding requests
may be retried. An expected SHA-256 compares content. When the same
catalog content is selected again, the same expected digest can match a
new request. WAL and shared-memory files belong to SQLite.

## Reproduce

Download the [SQLite 3.54.1 amalgamation](https://sqlite.org/2026/sqlite-amalgamation-3540100.zip)
and verify the published SHA3-256
`92281c86e2957f9b9305890f9ac04204caa7b677cc868dc326d942689df28e30`.
Use the directory that contains `sqlite3.c` and `sqlite3.h` as
`sqlite_source` and the compiler from [Mizume v0.6.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.6.0).
Download both [approved MBTA versions](../../../docs/measurements/gtfs/interactive-line-output/approved-member-ranges.json)
into `inputs`, using the names `20250521.zip` and `20261120.zip`.

```sh
python3 -m benchmarks.files.sqlite_live_catalog.construction \
  "$mizume" "$work/writer" "$sqlite_source"
python3 -m benchmarks.files.sqlite_live_catalog.construction \
  "$mizume" "$work/checkpoint" "$sqlite_source" --pause-before-commit
python3 -m benchmarks.files.sqlite_live_catalog.verify \
  "$work/writer/catalog-update" "$work/writer/archives/approved-sqlite.dylib" \
  "$inputs" --crash-checkpoint "$work/checkpoint/catalog-update"
```

Use the `.so` suffix on GNU/Linux. The independent connections and the
writer use the same SQLite version. The paused executable flushes dirty
pages to WAL before waiting. The verifier observes the old state from a
separate reader, interrupts before COMMIT and confirms that the catalog
and receipt were rolled back. It also runs the unmodified candidate with
no stdout reader, observes a committed request, and checks that replay
returns the same result after a later request. It compares the outcomes
with ordinary SQL on the same SQLite version. The paused executable is
generated only for the pre-commit test.
