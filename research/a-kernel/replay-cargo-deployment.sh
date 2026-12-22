#!/bin/sh
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
nightly=${1:-nightly-2026-08-21}
scratch=$(mktemp -d "${TMPDIR:-/tmp}/mizume-cargo-deployment.XXXXXX")
trap 'rm -r -- "$scratch"' EXIT
export CARGO_TARGET_DIR="$scratch/target"
cp -R "$here/fixtures/deployment" "$scratch/workspace"
workspace="$scratch/workspace"
manifest="$workspace/Cargo.toml"

fixture() {
    subcommand=$1
    shift
    cargo "$subcommand" --quiet --offline --locked --manifest-path "$manifest" "$@"
}

graph() {
    output=$1
    package=$2
    shift 2
    cargo "+$nightly" build --offline --locked --manifest-path "$manifest" \
        -p "$package" --bin "$package" "$@" --unit-graph -Z unstable-options >"$output"
}

compare() {
    profile=$1
    cargo run --quiet --locked --manifest-path "$here/Cargo.toml" \
        --bin cargo-deployment-impact -- "$scratch/before-$profile.json" "$scratch/after-$profile.json" reader
}

check_contract() {
    case "$1" in
        app) fixture test -p report-app ;;
        compat) fixture test -p report-app --features compat ;;
        host) fixture test -p report-host-app ;;
    esac
}

expect() {
    if [ "$1" != "$2" ]; then
        printf 'expected %s, got %s\n' "$2" "$1" >&2
        exit 1
    fi
}

graph "$scratch/before-app.json" report-app
graph "$scratch/before-compat.json" report-app --features compat
graph "$scratch/before-host.json" report-host-app
expect "$(fixture run -p report-app)" 'reader=stable, optimizer=stable'
for profile in app compat host; do check_contract "$profile"; done

# The candidate changes only one incoming feature request.
optimizer="$workspace/report-optimizer/Cargo.toml"
sed 's@path = "../report-format" }@path = "../report-format", features = ["compact-if-linked"] }@' \
    "$optimizer" >"$scratch/optimizer-candidate.toml"
cp "$scratch/optimizer-candidate.toml" "$optimizer"

graph "$scratch/after-app.json" report-app
graph "$scratch/after-compat.json" report-app --features compat
graph "$scratch/after-host.json" report-host-app
for profile in app compat host; do
    result=$(compare "$profile")
    printf '\n%s reader configuration\n%s\n' "$profile" "$result"
    case "$profile" in
        host)
            expect "$result" '[]'
            printf 'The recorded reader test still covers this configuration change.\n'
            ;;
        *)
            case "$result" in
                *'"engine"'*'"compact"'*) ;;
                *) echo 'expected a compact feature delta on engine' >&2; exit 1 ;;
            esac
            if check_contract "$profile" >"$scratch/test-$profile.txt" 2>&1; then
                expect "$profile" compat
                printf 'Reader contract passed.\n'
            else
                expect "$profile" app
                cat "$scratch/test-$profile.txt"
                case "$(cat "$scratch/test-$profile.txt")" in
                    *'left: "compact"'*'right: "stable"'*) ;;
                    *) echo 'expected the published tag to be compact instead of stable' >&2; exit 1 ;;
                esac
            fi
            ;;
    esac
done

# Ordinary Cargo controls check the same release conditions.
fixture test -p report-reader
expect "$(fixture run --bin report-optimizer -p report-optimizer)" 'no-engine'
fixture check --workspace
fixture test --workspace --all-features
expect "$(fixture run -p report-app)" 'reader=compact, optimizer=compact'
expect "$(fixture run -p report-host-app)" 'reader=stable, optimizer=no-engine'
check_contract host
cargo tree --offline --locked --manifest-path "$manifest" -p report-app -e features -i report-engine

# Keep the graph and turn compact formatting into explicit opt-in.
engine="$workspace/report-engine/src/lib.rs"
{
    printf 'pub fn report_tag() -> &\047static str { "stable" }\n\n'
    sed -n '/^#\[cfg(feature = "compact")\]/,$p' "$engine"
} >"$scratch/engine-repair.rs"
cp "$scratch/engine-repair.rs" "$engine"
optimizer_source="$workspace/report-optimizer/src/lib.rs"
sed 's/format::report_tag()/format::compact_tag()/' "$optimizer_source" >"$scratch/optimizer-repair.rs"
cp "$scratch/optimizer-repair.rs" "$optimizer_source"
graph "$scratch/repair-app.json" report-app
cmp "$scratch/after-app.json" "$scratch/repair-app.json"
expect "$(fixture run -p report-app)" 'reader=stable, optimizer=compact'
fixture test -p report-app

printf '\nThe explicit opt-in repair passed with the same Cargo unit graph.\n'
