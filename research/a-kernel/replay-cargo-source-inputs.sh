#!/bin/sh
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/mizume-cargo-source-inputs.XXXXXX")
trap 'rm -r -- "$scratch"' EXIT
cp -R "$here/fixtures/deployment" "$scratch/workspace"
workspace="$scratch/workspace"
target=$(rustc -vV | sed -n 's/^host: //p')
export CARGO_TARGET_DIR="$scratch/warm"
export CARGO_BUILD_DEP_INFO_BASEDIR="$workspace"
artifacts="$CARGO_TARGET_DIR/$target/debug"

run_product() {
    product=$1
    shift
    cargo run --quiet --offline --locked --manifest-path "$workspace/Cargo.toml" \
        --target "$target" -p "$product" --bin "$product" "$@"
}

expect() {
    if [ "$1" != "$2" ]; then
        printf 'expected %s, got %s\n' "$2" "$1" >&2
        exit 1
    fi
}

# Test the known literal tokens in this fixture's Cargo-generated dependency files.
products_recording() {
    for binary in report-app report-host-app report-optimizer; do
        dep_info="$artifacts/$binary.d"
        if [ ! -r "$dep_info" ]; then
            printf 'missing Cargo dependency file %s\n' "$dep_info" >&2
            return 1
        fi
        case " $(cat "$dep_info") " in
            *" $1 "*) printf '%s\n' "$binary" ;;
        esac
    done
}

mkdir -p "$workspace/shared settings/overrides"
printf 'stable\n' >"$workspace/shared settings/default.txt"
cat >"$workspace/report-app/src/main.rs" <<'RUST'
fn main() {
    println!("{}", include_str!("../../shared settings/default.txt").trim());
}
RUST
cat >"$workspace/report-host-app/src/main.rs" <<'RUST'
fn main() {
    println!("{}", env!("REPORT_TAG"));
}
RUST
cat >"$workspace/report-host-app/build.rs" <<'RUST'
fn main() {
    const TAG: &str = "../shared settings/overrides/tag.txt";
    println!("cargo:rerun-if-changed=build.rs");
    let value = match std::fs::read_to_string(TAG) {
        Ok(value) => value,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => "stable".to_owned(),
        Err(error) => panic!("{TAG}: {error}"),
    };
    println!("cargo:rustc-env=REPORT_TAG={}", value.trim());
}
RUST

expect "$(run_product report-app)" stable
expect "$(run_product report-host-app)" stable
expect "$(run_product report-optimizer)" no-engine
expect "$(products_recording 'shared\ settings/default.txt')" report-app

printf 'format-v2\n' >"$workspace/shared settings/default.txt"
expect "$(run_product report-app)" format-v2
expect "$(run_product report-host-app)" stable
expect "$(run_product report-optimizer)" no-engine
printf 'The shared compiler input selected report-app, whose tag became format-v2.\n'

override="$workspace/shared settings/overrides/tag.txt"
printf 'first override\n' >"$override"
expect "$(products_recording 'shared\ settings/overrides')" ''
expect "$(products_recording 'shared\ settings/overrides/tag.txt')" ''
expect "$(run_product report-host-app)" stable
expect "$(run_product report-host-app --target-dir "$scratch/clean")" 'first override'
printf 'The undeclared override changed only the clean build; the warm build stayed stable.\n'

# Cargo can track additions to an existing directory without listing each file
# in the artifact's dependency file.
rm -- "$override"
build_script="$workspace/report-host-app/build.rs"
sed 's@rerun-if-changed=build.rs@rerun-if-changed=../shared settings/overrides@' \
    "$build_script" >"$scratch/watched.rs"
cp "$scratch/watched.rs" "$build_script"
expect "$(run_product report-host-app)" stable
expect "$(products_recording 'shared\ settings/overrides')" report-host-app
expect "$(products_recording 'shared\ settings/overrides/tag.txt')" ''

printf 'second override\n' >"$override"
expect "$(run_product report-host-app)" 'second override'
expect "$(products_recording 'shared\ settings/overrides')" report-host-app
expect "$(products_recording 'shared\ settings/overrides/tag.txt')" ''
rm -- "$override"
expect "$(run_product report-host-app)" stable
printf 'The watched directory selected report-host-app for both addition and deletion.\n'
