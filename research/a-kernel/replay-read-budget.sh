#!/bin/sh
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
fixture="$here/fixtures/report/read-budget"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/mizume-read-budget.XXXXXX")
trap 'rm -r -- "$scratch"' EXIT
cargo build --quiet --offline --locked --manifest-path "$here/Cargo.toml" \
    --bin thread-read-budget --target-dir "$scratch/target"
rewriter="$scratch/target/debug/thread-read-budget"

cp "$fixture/source.rs" "$scratch/"
printf 'mod flow;\npub mod source;\npub use flow::*;\n' >"$scratch/lib.rs"

build_report() {
    # The legacy and injected controls share unused support for the other designs.
    rustc --edition=2024 -D warnings -A dead_code --crate-name report --crate-type rlib "$scratch/lib.rs" \
        -o "$scratch/libreport.rlib"
}

run_client() {
    rustc --edition=2024 --extern "report=$scratch/libreport.rlib" "$1" -o "$scratch/client"
    "$scratch/client"
}

cp "$fixture/flow.rs" "$scratch/flow.rs"
build_report
run_client "$fixture/external.rs" >"$scratch/legacy"

"$rewriter" "$fixture/flow.rs" scheduled >"$scratch/flow.rs"
grep -Fq 'fn fetch_with_read_scope(' "$scratch/flow.rs"
sed -n '/^pub fn unchecked_sample/,$p' "$fixture/flow.rs" >"$scratch/unaffected"
sed -n '/^pub fn unchecked_sample/,$p' "$scratch/flow.rs" >"$scratch/unaffected-candidate"
cmp "$scratch/unaffected" "$scratch/unaffected-candidate"
build_report
run_client "$fixture/external.rs" >"$scratch/rewritten"
cmp "$scratch/legacy" "$scratch/rewritten"
run_client "$fixture/observe.rs" >"$scratch/rewritten-observations"

# A later source revision inserts another direct caller.
sed 's/self::export(key)/self::forward(key)/' "$fixture/flow.rs" >"$scratch/revised.rs"
cat >>"$scratch/revised.rs" <<'RUST'

fn forward(key: u8) -> crate::source::ReadResult {
    self::export(key)
}
RUST
"$rewriter" "$scratch/revised.rs" scheduled >"$scratch/flow.rs"
grep -Fq 'fn forward(key: u8, read_scope:' "$scratch/flow.rs"
build_report
run_client "$fixture/observe.rs" >"$scratch/revised-observations"
cmp "$scratch/rewritten-observations" "$scratch/revised-observations"

cp "$fixture/injected.rs" "$scratch/flow.rs"
build_report
run_client "$fixture/external.rs" >"$scratch/injected"
cmp "$scratch/legacy" "$scratch/injected"
run_client "$fixture/observe.rs" >"$scratch/injected-observations"
cmp "$scratch/rewritten-observations" "$scratch/injected-observations"
printf 'The rewritten flow, later revision and injected Rust control produced the same budgeted outcomes and reads.\n'

# Calling the public compatibility shim from a protected path loses its scope.
"$rewriter" "$fixture/flow.rs" scheduled >"$scratch/candidate.rs"
sed 's/self::export_with_read_scope(key, read_scope)/let _ = read_scope; self::export(key)/' \
    "$scratch/candidate.rs" >"$scratch/flow.rs"
build_report
cat >"$scratch/bypass.rs" <<'RUST'
use report::{scheduled, source::{Charge, ReadScope, take_reads}};
fn main() {
    let mut scope = ReadScope::metered(1, Charge::Attempt);
    assert_eq!(scheduled(0, &mut scope), Ok(7));
    assert_eq!(take_reads(), [0, 1]);
}
RUST
run_client "$scratch/bypass.rs"
printf 'Routing the protected call through the public shim compiled and exceeded the budget.\n'

cp "$fixture/flow.rs" "$scratch/escape.rs"
cat >>"$scratch/escape.rs" <<'RUST'

pub fn deferred(key: u8) -> crate::source::ReadResult {
    let saved = self::export;
    saved(key)
}
RUST
if "$rewriter" "$scratch/escape.rs" scheduled >"$scratch/escaped" 2>"$scratch/diagnostic"; then
    echo 'expected the rewrite to reject a retained function value' >&2
    exit 1
fi
test ! -s "$scratch/escaped"
grep -F 'function self::export is used as a value' "$scratch/diagnostic"

expect_rustc_error() {
    if rustc --edition=2024 --extern "report=$scratch/libreport.rlib" "$1" \
        -o "$scratch/client" >"$scratch/diagnostic" 2>&1; then
        echo "expected rustc to reject $1" >&2
        exit 1
    fi
    grep -F "$2" "$scratch/diagnostic"
}

cp "$scratch/candidate.rs" "$scratch/flow.rs"
build_report
cat >"$scratch/callback.rs" <<'RUST'
use report::{scheduled, source::{Charge, ReadResult, ReadScope}};
fn retain(f: fn(u8) -> ReadResult) -> fn(u8) -> ReadResult { f }
fn main() {
    let mut scope = ReadScope::metered(1, Charge::Attempt);
    let _retained = retain(|key| scheduled(key, &mut scope));
}
RUST
expect_rustc_error "$scratch/callback.rs" 'closures can only be coerced to'

cat >"$scratch/first.rs" <<'RUST'
use report::{scheduled, source::{Charge, ReadResult, ReadScope}};
fn combine(_: &mut ReadScope, value: ReadResult) -> ReadResult { value }
fn main() {
    let mut scope = ReadScope::metered(1, Charge::Attempt);
    let _value = combine(&mut scope, scheduled(0, &mut scope));
}
RUST
expect_rustc_error "$scratch/first.rs" 'error[E0499]'

cat >"$scratch/drop.rs" <<'RUST'
use report::{export, scheduled, source::{Charge, ReadFailure, ReadResult, ReadScope, take_reads}};
struct Deferred;
impl Drop for Deferred {
    fn drop(&mut self) { let _ = export(0); }
}
fn request(_pending: Deferred, scope: &mut ReadScope) -> ReadResult {
    scheduled(0, scope)
}
fn main() {
    let mut scope = ReadScope::metered(1, Charge::Attempt);
    assert_eq!(request(Deferred, &mut scope), Err(ReadFailure::Exhausted));
    assert_eq!(take_reads(), [0, 0, 1]);
}
RUST
run_client "$scratch/drop.rs"
printf 'An ordinary Drop impl can read outside the explicit threaded calls.\n'
