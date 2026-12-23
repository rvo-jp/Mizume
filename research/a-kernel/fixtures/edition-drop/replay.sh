#!/bin/sh
set -eu
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
scratch=$(mktemp -d)
trap 'rm -r -- "$scratch"' EXIT
cd "$scratch"

compile_producer() {
    rustc --edition "$1" --crate-name report_macros --crate-type lib "$2" -o libreport_macros.rlib
}

trace_consumer() {
    rustc --edition "$1" -L dependency=. --extern report_macros=libreport_macros.rlib \
        "$source_dir/consumer.rs" -o consumer
    ./consumer
}

compile_producer 2021 "$source_dir/macros.rs"
old=$(trace_consumer 2021)
expected=$(printf '%s\n' 'tail: fallback,scope,temp' 'tuple: fallback,scope,observe,temp' \
    'stmt: fallback,temp,scope' 'forwarded: fallback,scope,temp' 'owner: producer')
test "$old" = "$expected"

upgraded_caller=$(trace_consumer 2024)
expected=$(printf '%s\n' 'tail: fallback,scope,temp' 'tuple: fallback,scope,observe,temp' \
    'stmt: fallback,temp,scope' 'forwarded: temp,fallback,scope' 'owner: producer')
test "$upgraded_caller" = "$expected"

# Run the ordinary migration for the producer without the independent consumer.
mkdir -p producer/src
cat > producer/Cargo.toml <<'MANIFEST'
[package]
name = "report-macros"
version = "0.1.0"
edition = "2021"
publish = false
MANIFEST
cp "$source_dir/macros.rs" producer/src/lib.rs
CARGO_TARGET_DIR="$scratch/target" cargo fix --edition --offline --allow-no-vcs \
    --manifest-path producer/Cargo.toml
grep -Fq 'expr_2021' producer/src/lib.rs
grep -Fq 'if let Some(())' producer/src/lib.rs
compile_producer 2024 producer/src/lib.rs
upgraded_producer=$(trace_consumer 2021)
expected=$(printf '%s\n' 'tail: temp,fallback,scope' 'tuple: temp,fallback,scope,observe' \
    'stmt: temp,fallback,scope' 'forwarded: fallback,scope,temp' 'owner: producer')
test "$upgraded_producer" = "$expected"

# Keep the fragment migration and preserve the 2021 if-let failure path with match.
sed 's/if let Some(()) = \$probe.lookup() { () } else \$missing/match $probe.lookup() { Some(()) => (), _ => $missing }/' \
    producer/src/lib.rs > matched.rs
compile_producer 2024 matched.rs
matched=$(trace_consumer 2021)
expected=$(printf '%s\n' 'tail: fallback,temp,scope' 'tuple: fallback,temp,scope,observe' \
    'stmt: fallback,temp,scope' 'forwarded: fallback,scope,temp' 'owner: producer')
test "$matched" = "$expected"

# An explicit local in the macro can outlive the scope guard and still die too
# early when the caller has work left to do in the enclosing statement.
sed '/^macro_rules! select_tail {/,/^}/ {
    /let _scope/i\
        let probe;
    /match \$probe.lookup()/i\
        probe = $probe;
    s/match \$probe.lookup()/match probe.lookup()/
}' matched.rs > bound.rs
compile_producer 2024 bound.rs
bound=$(trace_consumer 2021)
expected=$(printf '%s\n' 'tail: fallback,scope,temp' 'tuple: fallback,scope,temp,observe' \
    'stmt: fallback,temp,scope' 'forwarded: fallback,scope,temp' 'owner: producer')
test "$bound" = "$expected"

# A 2024 facade can re-export the unmodified 2021 definition.
rustc --edition 2021 --crate-name report_legacy --crate-type lib \
    "$source_dir/macros.rs" -o libreport_legacy.rlib
cat > facade.rs <<'RUST'
pub use report_legacy::{forward, owner, select_statement, select_tail};

pub fn owner_marker() -> &'static str {
    "facade"
}
RUST
rustc --edition 2024 --crate-name report_macros --crate-type lib \
    --extern report_legacy=libreport_legacy.rlib facade.rs -o libreport_macros.rlib
facade=$(trace_consumer 2021)
test "$facade" = "$old"
test "$(trace_consumer 2024)" = "$upgraded_caller"

# Moving a definition is a separate operation. Its $crate then names the new crate.
sed 's/"producer"/"helper"/' "$source_dir/macros.rs" > moved.rs
rustc --edition 2021 --crate-name report_legacy --crate-type lib moved.rs -o libreport_legacy.rlib
rustc --edition 2024 --crate-name report_macros --crate-type lib \
    --extern report_legacy=libreport_legacy.rlib facade.rs -o libreport_macros.rlib
test "$(trace_consumer 2021)" = "$(printf '%s\n' "$old" | sed 's/owner: producer/owner: helper/')"

printf '%s\n' 'Original producer' "$old" 'Producer migrated by cargo fix' "$upgraded_producer" \
    '2024 match' "$matched" '2024 explicit binding' "$bound" '2024 facade with 2021 definition' "$facade"
