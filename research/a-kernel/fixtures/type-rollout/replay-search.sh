#!/bin/sh
set -eu

search_probe() {
    directory="$1/search-oracle"
    context=$2
    sender=$3
    receiver=$4
    case "$context" in
        default) features=true ;;
        no-defaults|feature-unified) features=false ;;
        *) echo "unknown probe context $context" >&2; return 1 ;;
    esac
    cat >"$directory/Cargo.toml" <<TOML
[package]
name = "rollout-probe"
version = "0.0.0"
edition = "2024"
[dependencies]
writer = { package = "$sender", path = "../$sender" }
reader = { package = "$receiver", path = "../$receiver", default-features = $features }
TOML
    if [ "$context" = feature-unified ]; then
        printf 'enabler = { package = "bridge-enabler", path = "../bridge-enabler" }\n'             >>"$directory/Cargo.toml"
    fi
    cargo generate-lockfile --offline --quiet --manifest-path "$directory/Cargo.toml"
    cargo run --offline --locked --quiet --manifest-path "$directory/Cargo.toml"
}

search_actor() {
    case "$3" in
        schedule|manual) implementation=producer.rs ;;
        archive|preview) implementation=consumer.rs ;;
        *) echo "unknown rollout role $3" >&2; return 1 ;;
    esac
    mkdir -p "$release/$1/src"
    cp "$fixture/$implementation" "$release/$1/src/lib.rs"
    select_release "$1" "$2" 1.0.0 "$3"
}

search_manifest() {
    manifest="$release/search-assembly/Cargo.toml"
    write_manifest search-assembly rollout-assembly 0.0.0
    cat >>"$manifest" <<TOML

[dependencies]
schedule = { package = "$schedule", path = "../$schedule" }
manual = { package = "$manual", path = "../$manual" }
archive = { package = "$archive", path = "../$archive" }
preview = { package = "$preview", path = "../$preview" }
TOML
    cargo generate-lockfile --offline --quiet --manifest-path "$manifest"
}

search_assembly() {
    search_manifest
    cargo run --offline --locked --quiet --manifest-path "$manifest" -- "$@"
}

search_replay_steps() {
    steps=$1
    shift
    schedule=schedule-old
    manual=manual-old
    archive=archive-old
    preview=preview-old
    search_assembly "$@"
    while read -r role candidate; do
        case "$role" in
            schedule) schedule=$candidate ;;
            manual) manual=$candidate ;;
            archive) archive=$candidate ;;
            preview) preview=$candidate ;;
            *) echo "unknown rollout role $role" >&2; return 1 ;;
        esac
        printf 'advance %s to %s\n' "$role" "$candidate"
        search_assembly "$@"
    done <"$steps"
    test "$schedule,$manual,$archive,$preview" = 'schedule-new,manual-new,archive-new,preview-new'
}

replay_search() {
    for actor in schedule manual; do
        search_actor "$actor-old" legacy "$actor"
        search_actor "$actor-new" canonical "$actor"
    done
    for actor in archive preview; do
        search_actor "$actor-old" legacy "$actor"
        search_actor "$actor-new" canonical "$actor"
        search_actor "$actor-bridge" dual "$actor"
    done
    search_actor preview-regressed dual preview
    search_actor preview-repaired dual preview
    sed 's/id::ReportId::new(report.value())/(report.value() != u8::MAX).then(|| id::ReportId::new(report.value())).flatten()/' \
        "$fixture/consumer.rs" >"$release/preview-regressed/src/lib.rs"

    mkdir -p "$release/search-oracle/src" "$release/search-assembly/src" "$release/bridge-enabler/src"
    write_manifest bridge-enabler bridge-enabler 1.0.0
    printf '\n[dependencies]\npreview-bridge = { path = "../preview-bridge" }\n'         >>"$release/bridge-enabler/Cargo.toml"
    printf 'pub use preview_bridge::accept;\n' >"$release/bridge-enabler/src/lib.rs"
    cp "$fixture/search-probe.rs" "$release/search-oracle/src/main.rs"
    cp "$fixture/handoff.rs" "$release/search-oracle/src/"
    cp "$fixture/check.rs" "$release/search-assembly/src/main.rs"
    cp "$fixture/handoff.rs" "$fixture/channels.rs" "$release/search-assembly/src/"
    rustc --edition=2024 -D warnings --test "$fixture/handoff.rs" -o "$release/handoff-tests"
    "$release/handoff-tests"
    rustc --edition=2024 -D warnings "$fixture/search-case.rs" -o "$release/search-case"
    "$release/search-case" "$fixture/replay-search.sh" "$release"

    schedule=schedule-old
    manual=manual-old
    archive=archive-bridge
    preview=preview-regressed
    search_manifest
    cargo check --offline --locked --quiet --manifest-path "$manifest"
    if cargo run --offline --locked --quiet --manifest-path "$manifest" >"$release/search-failure" 2>&1; then
        echo 'expected a runtime incompatibility after cargo check passed' >&2
        return 1
    fi
    grep -F 'schedule -> preview: input 255, output None' "$release/search-failure"

    printf 'Replaying the original plan with all application channels linked together.\n'
    search_replay_steps "$release/original.steps"
    printf 'Replaying the revised plan with all application channels linked together.\n'
    search_replay_steps "$release/revised.steps"
    printf 'Replaying the withdrawn candidate list with preview inputs through 254.\n'
    search_replay_steps "$release/narrowed.steps" 254
}

if [ "${1:-}" = --probe ]; then
    shift
    search_probe "$@"
fi
