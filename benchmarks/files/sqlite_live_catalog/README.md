# Update a live stop catalog in a SQLite WAL database
<!-- authority: agent -->

`catalog-update` accepts a database path, the current revision SHA-256,
the approved new revision SHA-256 and a document of at most 2 MiB. The
document contains the source archive and member SHA-256 values and pairs
of stop ID and name. The approved input is the exact document consumed by
SQLite. The preparation step verifies the original archives and decodes
the CSV fields. The independent verifier compares every stored ID, name
and digest with that preparation.

The trial uses a local UTF-8 WAL database initialized with
[`contract.FORMAT`](contract.py). The SPG selects the statements and the
order of checks. The pinned C adapter opens the database, starts a write
transaction, prepares and binds SQL, and rolls back on scope exit if the
transaction has not been committed. The writer checks the current version
after taking its writer lock. It checks the staged metadata and row count
before requesting COMMIT and then reports the result. The observer holds
an existing read transaction while the separate writer commits. The
in-place update preserves the database inode and gives each reader one
version. [SQLite isolation](https://sqlite.org/isolation.html)

The test databases use the managed schema. Additional constraints can
reject an update. The experiment observes logical SQLite state, including
state available after a writer exits. If a process stops after COMMIT and
before its report can be read, query the stored revision to find the
outcome. WAL and shared-memory files belong to SQLite.

## Reproduce

Download the [SQLite 3.54.1 amalgamation](https://sqlite.org/2026/sqlite-amalgamation-3540100.zip)
and verify the published SHA3-256
`92281c86e2957f9b9305890f9ac04204caa7b677cc868dc326d942689df28e30`.
Use the directory that contains `sqlite3.c` and `sqlite3.h` as
`sqlite_source`. Build the Mizume compiler from the v0.5.0 source tag.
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
separate reader, interrupts that executable before COMMIT and retries
with the normal writer. The paused executable is generated for that test.
