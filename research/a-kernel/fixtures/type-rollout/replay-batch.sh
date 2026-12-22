#!/bin/sh
set -eu

fixture=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
root=$1
promoter=$2
revision=$3
snapshot="$root/batch-input"
store="$root/batch-store"
request="$root/batch-request.json"

mkdir -p "$snapshot" "$store"
cp -R "$root/alpha" "$root/beta" "$root/preview" "$snapshot/"
cp "$root/alpha-before.lock" "$snapshot/alpha/Cargo.lock"
cp -R "$snapshot/beta" "$snapshot/rollback"
cp -R "$snapshot/preview" "$snapshot/beta-reader"
sed 's@path = "../preview"@path = "../beta-reader"@' "$snapshot/beta/Cargo.toml" >"$root/beta-handoff.toml"
cp "$root/beta-handoff.toml" "$snapshot/beta/Cargo.toml"

# This independent reader still supports only the legacy value.
cat >"$snapshot/beta-reader/src/lib.rs" <<'RUST'
use std::any::Any;

pub fn accept(payload: &dyn Any) -> Option<u8> {
    payload.downcast_ref::<legacy::ReportId>().map(legacy::ReportId::value)
}
RUST
cat >"$request" <<JSON
{
  "package": "writer",
  "revision": "$revision",
  "assemblies": [
    { "name": "alpha", "probe": "alpha", "action": "advance" },
    { "name": "beta", "probe": "beta", "action": "advance" },
    { "name": "rollback", "probe": "beta", "action": "retain" }
  ]
}
JSON

run_probe() {
    cargo run --quiet --offline --locked --manifest-path "$1/Cargo.toml"
}

test "$(run_probe "$snapshot/alpha")" = 'legacy writer: 256 verified'
test "$(run_probe "$snapshot/beta")" = 'legacy writer: 256 verified'
if "$promoter" "$snapshot" "$request" "$store" >"$root/batch-rejected.txt" 2>&1; then
    echo 'expected the batch to fail at the legacy-only Beta reader' >&2
    exit 1
fi
cat "$root/batch-rejected.txt"
case "$(cat "$root/batch-rejected.txt")" in
    *'beta: cargo run failed'*'canonical writer: input 0, output None'*) ;;
    *) echo 'missing the Beta contract failure' >&2; exit 1 ;;
esac
test -z "$(ls -A "$store")"
cmp "$snapshot/alpha/Cargo.lock" "$root/alpha-before.lock"
cmp "$snapshot/beta/Cargo.lock" "$root/beta-rollback.lock"

cp "$fixture/consumer.rs" "$snapshot/beta-reader/src/lib.rs"
candidate=$("$promoter" "$snapshot" "$request" "$store")
test -f "$candidate/promotion.json"
test "$(run_probe "$candidate/alpha")" = 'canonical writer: 256 verified'
test "$(run_probe "$candidate/beta")" = 'canonical writer: 256 verified'
test "$(run_probe "$candidate/rollback")" = 'legacy writer: 256 verified'
cmp "$candidate/rollback/Cargo.lock" "$root/beta-rollback.lock"
cmp "$snapshot/alpha/Cargo.lock" "$root/alpha-before.lock"
cmp "$snapshot/beta/Cargo.lock" "$root/beta-rollback.lock"
printf 'One promotion produced two verified locks and retained the verified rollback.\n'

# Cargo's ordinary scoped update may add a transitive package without a
# behavioral regression. That still falls outside this promotion's authority.
mkdir -p "$root/writer/helper/src"
cat >"$root/writer/helper/Cargo.toml" <<'TOML'
[package]
name = "handoff-helper"
version = "1.0.0"
edition = "2024"
publish = false
TOML
printf 'pub fn retain(value: u8) -> u8 { value }\n' >"$root/writer/helper/src/lib.rs"
printf 'helper = { package = "handoff-helper", path = "helper" }\n' >>"$root/writer/Cargo.toml"
sed 's/new(value)/new(helper::retain(value))/' "$fixture/producer.rs" >"$root/writer/src/lib.rs"
git -C "$root/writer" add Cargo.toml src helper
git -C "$root/writer" -c core.hooksPath=/dev/null -c commit.gpgsign=false \
    -c user.name='Local replay' -c user.email='replay@example.invalid' commit -qm 'Add a provider dependency'
collateral=$(git -C "$root/writer" rev-parse HEAD)
cp -R "$candidate" "$root/batch-control"
cargo update -q --manifest-path "$root/batch-control/alpha/Cargo.toml" -p writer --precise "$collateral"
test "$(run_probe "$root/batch-control/alpha")" = 'canonical writer: 256 verified'
sed "s/$revision/$collateral/" "$request" >"$root/collateral-request.json"
if "$promoter" "$snapshot" "$root/collateral-request.json" "$store" >"$root/collateral-rejected.txt" 2>&1; then
    echo 'an additional package identity was unexpectedly authorized' >&2
    exit 1
fi
case "$(cat "$root/collateral-rejected.txt")" in
    *'changed other package identities'*'handoff-helper'*) ;;
    *) echo 'missing the additional package in the rejection' >&2; exit 1 ;;
esac
test "$(ls -A "$store")" = "$(basename -- "$candidate")"
printf 'The ordinary locked probe passed, but promotion refused the additional package.\n'
