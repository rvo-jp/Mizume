#!/bin/sh
set -eu

if [ "$#" -gt 1 ]; then
    printf 'usage: %s [CROSS-TARGET]\n' "$0" >&2
    exit 2
fi

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
fixture="$here/fixtures/linked-registry"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/mizume-linked-registry.XXXXXX")
trap 'rm -r -- "$scratch"' EXIT
export CARGO_TARGET_DIR="$scratch/target"
policy="$fixture/app/required-stages.txt"
admit="$CARGO_TARGET_DIR/release/admit"

cargo_fixture() {
    verb=$1
    shift
    cargo "$verb" --offline --locked --release --manifest-path "$fixture/Cargo.toml" \
        --config 'profile.release.strip="symbols"' "$@"
}

check_missing_validator() {
    if "$admit" "$1" "$policy" >"$scratch/rejection" 2>&1; then
        printf 'unexpected admission: %s\n' "$1" >&2
        exit 1
    fi
    cat "$scratch/rejection"
    grep -Fq 'linked [(10, 1)]' "$scratch/rejection"
}

rustc --version
cargo_fixture test -p app
cargo_fixture build -p admit

app="$CARGO_TARGET_DIR/release/app"
cargo_fixture build -p app
test "$("$app")" = '10/1 compile'
check_missing_validator "$app"

cargo_fixture build -p app --features attach-validator
"$admit" "$app" "$policy"
test "$("$app")" = '10/1 compile
20/1 validate'

cargo_fixture build -p app --features attach-validator,validator/different-implementation
"$admit" "$app" "$policy"
test "$("$app")" = '10/1 compile
20/1 skipped'

if [ "$#" -eq 1 ]; then
    cross_app="$CARGO_TARGET_DIR/$1/release/app"
    cargo_fixture build --target "$1" -p app
    check_missing_validator "$cross_app"
    cargo_fixture build --target "$1" -p app --features attach-validator
    "$admit" "$cross_app" "$policy"
fi
