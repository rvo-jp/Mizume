#!/bin/sh
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
fixture="$here/fixtures/type-rollout"
release=$(mktemp -d "${TMPDIR:-/tmp}/mizume-type-rollout.XXXXXX")
trap 'rm -r -- "$release"' EXIT
export CARGO_TARGET_DIR="$release/target"

write_manifest() {
    printf '[package]\nname = "%s"\nversion = "%s"\nedition = "2024"\npublish = false\n' "$2" "$3" >"$release/$1/Cargo.toml"
}

if [ "${1:-}" = --extract ]; then
    . "$fixture/replay-extraction.sh"
    replay_extraction
    exit
fi

for model in legacy canonical reexport; do
    mkdir -p "$release/$model/src"
done
write_manifest legacy report-model 1.0.0
write_manifest canonical report-core 2.0.0
write_manifest reexport report-model 1.1.0
cp "$fixture/model.rs" "$release/legacy/src/lib.rs"
cp "$fixture/model.rs" "$release/canonical/src/lib.rs"
printf 'pub use core_model::ReportId;\n' >"$release/reexport/src/lib.rs"
printf '\n[dependencies]\ncore_model = { package = "report-core", path = "../canonical" }\n' >>"$release/reexport/Cargo.toml"

select_release() (
    actor=$1
    model=$2
    version=$3
    role=${4:-$actor}
    case "$model" in
        legacy|reexport) identity_package=report-model ;;
        canonical|dual) identity_package=report-core ;;
        *) echo "unknown model $model" >&2; return 1 ;;
    esac
    model_path=$model
    if [ "$model" = dual ]; then model_path=canonical; fi
    write_manifest "$actor" "$actor" "$version"
    printf '\n[dependencies]\nid = { package = "%s", path = "../%s" }\n' "$identity_package" "$model_path" >>"$release/$actor/Cargo.toml"
    case "$role" in
        archive|preview)
            if [ "$model" = dual ]; then
                printf 'legacy = { package = "report-model", path = "../legacy" }\n' >>"$release/$actor/Cargo.toml"
            fi
            printf '\n[features]\naccept-legacy = []\n' >>"$release/$actor/Cargo.toml"
            if [ "$model" = dual ]; then
                printf 'default = ["accept-legacy"]\n' >>"$release/$actor/Cargo.toml"
            fi
            ;;
    esac
)

if [ "${1:-}" = --search ]; then
    . "$fixture/replay-search.sh"
    replay_search
    exit
fi

for sender in schedule manual; do
    mkdir -p "$release/$sender/src"
    cp "$fixture/producer.rs" "$release/$sender/src/lib.rs"
    select_release "$sender" legacy 1.0.0
done
for reader in archive preview; do
    mkdir -p "$release/$reader/src"
    cp "$fixture/consumer.rs" "$release/$reader/src/lib.rs"
    select_release "$reader" legacy 1.0.0
done
mkdir -p "$release/app/src" "$release/proof/src"
write_manifest app handoff-app 0.0.0
cp "$fixture/check.rs" "$release/app/src/main.rs"
cp "$fixture/handoff.rs" "$release/app/src/"
cp "$fixture/channels.rs" "$release/app/src/channels.rs"
printf '\n[dependencies]\n' >>"$release/app/Cargo.toml"
for package in schedule manual archive preview; do
    printf '%s = { path = "../%s" }\n' "$package" "$package" >>"$release/app/Cargo.toml"
done
write_manifest proof handoff-proof 0.0.0
cp "$fixture/preflight.rs" "$release/proof/src/main.rs"
cat >>"$release/proof/Cargo.toml" <<'TOML'

[dependencies]
legacy = { package = "report-model", path = "../legacy" }
canonical = { package = "report-core", path = "../canonical" }
TOML

cargo_local() {
    stage=$1
    action=$2
    cargo "$action" --quiet --offline --manifest-path "$release/$stage/Cargo.toml"
}

require_failure() {
    failing_stage=$1
    expected=$2
    if cargo_local "$failing_stage" run >"$release/failure.txt" 2>&1; then
        echo "expected failure in $failing_stage" >&2
        exit 1
    fi
    cat "$release/failure.txt"
    case "$(cat "$release/failure.txt")" in
        *"$expected"*) ;;
        *) echo "missing failure witness: $expected" >&2; exit 1 ;;
    esac
}

# First test the ordinary coordinated rebuild using public re-exports.
cargo_local app run
select_release schedule canonical 2.0.0
cargo_local app check
duplicates=$(cargo tree --offline --manifest-path "$release/app/Cargo.toml" -d)
test -z "$duplicates"
require_failure app 'schedule -> archive: input 0, output None'
select_release manual canonical 2.0.0
select_release archive reexport 1.1.0
select_release preview reexport 1.1.0
cargo_local app run
select_release schedule legacy 1.0.0
require_failure app 'schedule -> archive: input 0, output None'

# Start from the old deployment and apply the derived one-release-at-a-time plan.
select_release manual legacy 1.0.0
select_release archive legacy 1.0.0
select_release preview legacy 1.0.0

# A stricter constructor invalidates the bridge before it changes any actor.
sed 's/Some(Self(value))/(value != 0).then_some(Self(value))/' "$fixture/model.rs" >"$release/canonical/src/lib.rs"
require_failure proof 'value 0: legacy Some(0), canonical None, conversion None'
cp "$fixture/model.rs" "$release/canonical/src/lib.rs"

cargo_local proof run
rustc --edition=2024 "$fixture/plan.rs" -o "$release/plan"
"$release/plan" >"$release/steps.txt"
while read -r step actor; do
    printf '%s %s\n' "$step" "$actor"
    case "$step" in
        expand) select_release "$actor" dual 1.1.0 ;;
        switch|retire) select_release "$actor" canonical 2.0.0 ;;
        *) echo "unknown rollout step $step" >&2; exit 1 ;;
    esac
    cargo_local app run
done <"$release/steps.txt"

promoter=
case "${1:-}" in
    '') ;;
    --batch)
        host=$(rustc -vV | sed -n 's/^host: //p')
        cargo build --quiet --locked --manifest-path "$here/Cargo.toml" \
            --bin cargo-promote-dependency --target "$host" --target-dir "$release/tool-target"
        promoter="$release/tool-target/$host/debug/cargo-promote-dependency"
        ;;
    *) echo 'usage: replay-type-rollout.sh [--batch|--search|--extract]' >&2; exit 1 ;;
esac
sh "$fixture/replay-retirement.sh" "$release" "$promoter"
