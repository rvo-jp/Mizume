# Keep a compiled C client working while reordering a graph function
<!-- authority: agent -->

The trial starts from a tracked and Git-approved SPG, with a C export
that consumes the two live BLOBs from an SQLite stop catalog.
The requested edit permutes the same two readonly arguments inside
the SPG. An edit planner verifies the base bytes, checks the existing
parameter IDs and emits one structural transaction. Its old C symbol
now forwards from the previous physical argument order to the revised
function. It adds a second C symbol in the new order. A synthetic
internal SPG caller exercises the direct call edit. Its two arguments
are already-evaluated variables, so changing the positions of the
reads preserves evaluation effects. The trial assumes a closed SPG.
Other public SPG callers must use the designated migration path.

The experiment supports this specific direct C signature in the
selected graph. It refuses unfamiliar operations, multiple C
entrances to the affected function and direct SPG requirements
needing their own migration. It derives the Kernel's snapshot guard
from a copy of the approved Git bytes. After publication, a request
with the current revision and the old guard must fail without writing
the graph or a library.
It does not infer argument meanings from their types or from names
in independently constructed graphs.

Compile the old standalone C SQLite client once. Then emit a
deliberately wrong forwarding order using the same C types.
The native retained examples reject it, leaving the approved SPG and
previous library intact. The correct transaction preserves all old
requirements, verifies four examples, and adds a second public C
symbol. Replace the linked library without rebuilding the client
and replay the two versions of the real catalog. The recovered old
fingerprints and the new-order entry are checked independently.

Use the dependencies and approved inputs from the
[existing SQLite trial](https://github.com/rvo-jp/Mizume/tree/010edddc4ed7f99e5ed55d2fbc9ed18985d76d05/benchmarks/files/sqlite_live_catalog).
Pass its exact checkout, unmodified pinned SQLite header and library,
MBTA input directory and native `catalog-update`. Use a fresh work
directory and the v0.5.0 Mizume compiler.

```sh
python3 -m benchmarks.native.linked_c_argument_migration.workflow \
  "$mizume" "$work" "$sqlite_checkout" "$sqlite_include" "$sqlite_library" \
  "$mbta_zip_directory" "$catalog_update"
```

A simpler alternative is to preserve the old function and add a
new-order forwarding entry. It works in Mizume and ordinary native
languages, and does not touch existing calls. The trial exercises a
case where there is a reason to change the implementation's argument
order, with unchanged native callers. It does not measure comparative
development costs or make the mechanical planner a public Kernel API.
