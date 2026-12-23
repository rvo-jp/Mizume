#!/bin/sh
set -eu

fixture=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
root="$1/retirement"
promoter=${2:-}
mkdir -p "$root"
export CARGO_HOME="$root/cargo-home"

write_package() {
    mkdir -p "$root/$1/src"
    printf '[package]\nname = "%s"\nversion = "1.0.0"\nedition = "2024"\npublish = false\n' "$2" >"$root/$1/Cargo.toml"
}

snapshot() {
    git -C "$root/$1" add Cargo.toml src
    git -C "$root/$1" -c core.hooksPath=/dev/null -c commit.gpgsign=false \
        -c user.name='Local replay' -c user.email='replay@example.invalid' commit -qm "$2"
    git -C "$root/$1" rev-parse HEAD
}

expect() {
    if [ "$1" != "$2" ]; then
        printf 'expected %s, got %s\n' "$2" "$1" >&2
        exit 1
    fi
}

write_package legacy report-legacy
write_package canonical report-canonical
for model in legacy canonical; do
    cp "$fixture/model.rs" "$root/$model/src/lib.rs"
    git -C "$root/$model" init -q
    snapshot "$model" 'Fixture model' >/dev/null
done
write_package writer writer
cp "$fixture/producer.rs" "$root/writer/src/lib.rs"
git -C "$root/writer" init -q
printf '\n[dependencies]\nid = { package = "report-legacy", git = "file://%s/legacy" }\n' "$root" >>"$root/writer/Cargo.toml"
legacy_writer=$(snapshot writer 'Emit legacy IDs')

write_package preview preview
cp "$fixture/consumer.rs" "$root/preview/src/lib.rs"
cat >>"$root/preview/Cargo.toml" <<TOML

[dependencies]
id = { package = "report-canonical", git = "file://$root/canonical" }
legacy = { package = "report-legacy", git = "file://$root/legacy" }

[features]
accept-legacy = []
default = ["accept-legacy"]
TOML

run_locked() {
    cargo run --quiet --locked --manifest-path "$root/$1/Cargo.toml"
}

for application in alpha beta; do
    write_package "$application" "$application"
    cp "$fixture/check-locked.rs" "$root/$application/src/main.rs"
    cp "$fixture/handoff.rs" "$root/$application/src/"
    cat >>"$root/$application/Cargo.toml" <<TOML

[dependencies]
writer = { git = "file://$root/writer" }
preview = { path = "../preview" }
canonical = { package = "report-canonical", git = "file://$root/canonical" }
legacy = { package = "report-legacy", git = "file://$root/legacy" }
TOML
    cargo generate-lockfile -q --manifest-path "$root/$application/Cargo.toml"
    expect "$(run_locked "$application")" 'legacy writer: 256 verified'
done
cp "$root/beta/Cargo.lock" "$root/beta-rollback.lock"
if [ -n "$promoter" ]; then
    cp "$root/alpha/Cargo.lock" "$root/alpha-before.lock"
fi

sed "s@report-legacy\(.*\)/legacy@report-canonical\1/canonical@" \
    "$root/writer/Cargo.toml" >"$root/canonical-writer.toml"
cp "$root/canonical-writer.toml" "$root/writer/Cargo.toml"
canonical_writer=$(snapshot writer 'Emit canonical IDs')
cargo update -q --manifest-path "$root/alpha/Cargo.toml" -p writer --precise "$canonical_writer"
expect "$(run_locked alpha)" 'canonical writer: 256 verified'
expect "$(run_locked beta)" 'legacy writer: 256 verified'
cmp "$root/beta/Cargo.lock" "$root/beta-rollback.lock"

# The candidate edits the shared reader body. The two root locks still select
# the same writer revisions. All receipts below concern this candidate.
cat >"$root/preview/src/lib.rs" <<'RUST'
use std::any::Any;

pub fn accept(payload: &dyn Any) -> Option<u8> {
    payload.downcast_ref::<id::ReportId>().map(id::ReportId::value)
}
RUST
rustc --edition=2024 "$fixture/retire.rs" -o "$root/retire"
receipts="$root/receipts.tsv"
alpha_current="alpha@$canonical_writer"
beta_rollback="beta@$legacy_writer"
beta_current="beta@$canonical_writer"

expect "$(run_locked alpha)" 'canonical writer: 256 verified'
printf '%s\tpass\n' "$alpha_current" >"$receipts"
if observation=$("$root/retire" "$receipts" "$alpha_current" "$beta_rollback"); then
    echo 'a missing assembly receipt was accepted' >&2
    exit 1
fi
expect "$observation" "unverified: $beta_rollback"
printf '%s\n' "$observation"

expect_legacy_failure() {
    if run_locked beta >"$root/failed-beta.txt" 2>&1; then
        echo 'the canonical-only reader unexpectedly handled the rollback writer' >&2
        exit 1
    fi
    expect "$(cat "$root/failed-beta.txt")" 'legacy writer: input 0, output None'
}

expect_legacy_failure
printf '%s\tincompatible\n' "$beta_rollback" >>"$receipts"
cargo update -q --manifest-path "$root/beta/Cargo.toml" -p writer --precise "$canonical_writer"
expect "$(run_locked beta)" 'canonical writer: 256 verified'
printf '%s\tpass\n' "$beta_current" >>"$receipts"

# These two decisions consume the same receipts and differ only in the policy.
"$root/retire" "$receipts" "$alpha_current" "$beta_current"
if observation=$("$root/retire" "$receipts" "$alpha_current" "$beta_current" "$beta_rollback"); then
    echo 'retirement was approved for a supported, incompatible rollback' >&2
    exit 1
fi
expect "$observation" "incompatible: $beta_rollback"
printf '%s\n' "$observation"

cp "$root/beta-rollback.lock" "$root/beta/Cargo.lock"
expect_legacy_failure
printf 'The saved beta lock reproduced the failed rollback with the canonical-only reader.\n'
cp "$fixture/consumer.rs" "$root/preview/src/lib.rs"
expect "$(run_locked beta)" 'legacy writer: 256 verified'
printf 'Rolling back the reader together with the writer restored all 256 results.\n'

if [ -n "$promoter" ]; then
    sh "$fixture/replay-batch.sh" "$root" "$promoter" "$canonical_writer"
fi
