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

release_target=$(rustc -vV | sed -n 's/^host: //p')
normal_optimizer=stable
host_optimizer=no-engine
detail_supported=false

only_executable_record() {
    jq -cse '
        map(select(.reason == "compiler-artifact" and .target.kind == ["bin"] and .executable != null))
        | if length == 1 then .[0] else error("expected exactly one executable record") end
    ' "$1"
}

release_binary() {
    profile=$1
    case "$profile" in
        app) package=report-app; set -- ;;
        compat) package=report-app; set -- --features compat ;;
        host) package=report-host-app; set -- ;;
        *) printf 'unknown release profile %s\n' "$profile" >&2; return 1 ;;
    esac
    target_dir="$scratch/release-builds/$profile"
    mkdir -p "$target_dir"
    fixture build -p "$package" --bin "$package" --target "$release_target" \
        --target-dir "$target_dir" --message-format=json "$@" >"$target_dir/messages.jsonl" ||
        { cat "$target_dir/messages.jsonl" >&2; return 1; }
    only_executable_record "$target_dir/messages.jsonl" >"$target_dir/executable.json" || return 1
    jq -er '.executable' "$target_dir/executable.json"
}

run_release() (
    cd "$workspace" || exit 1
    "$1" "$2"
)

prepare_release_observations() {
    record="$scratch/release-observations/$1"
    if cmp -s "$record/bin" "$2"; then
        return
    fi
    if [ -d "$record" ]; then
        rm -r -- "$record"
    fi
    mkdir -p "$record"
    cp "$2" "$record/bin"
    captured=$((captured + 1))
    captured_bytes=$((captured_bytes + $(wc -c <"$2")))
}

review_release() {
    profile=$1
    invocation=$2
    expected=$3
    current=$4
    observation="$scratch/release-observations/$profile/$invocation.output"
    if [ -r "$observation" ]; then
        actual=$(cat "$observation")
        reused=$((reused + 1))
    else
        actual=$(run_release "$current" "$invocation") || return 1
        printf '%s\n' "$actual" >"$observation"
        selected=$((selected + 1))
    fi

    # Control. Run every declared invocation without using the saved result.
    full=$(run_release "$current" "$invocation") || return 1
    checked=$((checked + 1))
    expect "$actual" "$full"
    if [ "$actual" != "$expected" ]; then
        printf '%s/%s: expected %s, got %s\n' "$profile" "$invocation" "$expected" "$actual" >&2
        return 1
    fi
}

review_stage() {
    stage=$1
    selected=0
    reused=0
    checked=0
    captured=0
    captured_bytes=0
    app_binary=$(release_binary app)
    compat_binary=$(release_binary compat)
    host_binary=$(release_binary host)
    prepare_release_observations app "$app_binary"
    prepare_release_observations compat "$compat_binary"
    prepare_release_observations host "$host_binary"
    review_release app default "reader=stable, optimizer=$normal_optimizer" "$app_binary"
    review_release compat default "reader=stable, optimizer=$normal_optimizer" "$compat_binary"
    review_release host default "reader=stable, optimizer=$host_optimizer" "$host_binary"
    if [ "$detail_supported" = true ]; then
        review_release app detail "detail: reader=stable, optimizer=$normal_optimizer" "$app_binary"
    fi
    printf '%s selected=%s reused=%s full-ci=%s artifact-copies=%s bytes=%s\n' \
        "$stage" "$selected" "$reused" "$checked" "$captured" "$captured_bytes"
}

graph "$scratch/before-app.json" report-app
graph "$scratch/before-compat.json" report-app --features compat
graph "$scratch/before-host.json" report-host-app
expect "$(fixture run -p report-app)" 'reader=stable, optimizer=stable'
for profile in app compat host; do check_contract "$profile"; done
review_stage initial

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
normal_optimizer=compact
review_stage separated-optimizer

# Revision 2. Change the Host label via a declared input to its build script.
cat >"$workspace/report-host-app/build.rs" <<'RUST'
fn main() {
    let path = "host-label.txt";
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed={path}");
    let label = match std::fs::read_to_string(path) {
        Ok(label) => label,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            optimizer::observer_tag().to_owned()
        }
        Err(error) => panic!("{path}: {error}"),
    };
    println!("cargo:rustc-env=OPTIMIZER_TAG={}", label.trim());
}
RUST
printf 'scheduled\n' >"$workspace/report-host-app/host-label.txt"
host_optimizer=scheduled
review_stage host-label

# Revision 3. Add an invocation to the ordinary application.
app="$workspace/report-app/src/main.rs"
cat >"$app" <<'RUST'
fn main() {
    let detailed = std::env::args().nth(1).as_deref() == Some("detail");
    let prefix = if detailed { "detail: " } else { "" };
    let optimizer_tag = optimizer::observer_tag();
    let reader_tag = if detailed { optimizer_tag } else { reader::export_tag() };
    println!("{prefix}reader={reader_tag}, optimizer={optimizer_tag}");
}

#[test]
fn published_tag() {
    assert_eq!(reader::export_tag(), "stable");
}
RUST
fixture test -p report-app
bad_app=$(release_binary app)
cp "$bad_app" "$scratch/earlier-app"
app_record="$scratch/release-builds/app/executable.json"
cp "$app_record" "$scratch/earlier-app.json"
expect "$(run_release "$bad_app" default)" 'reader=stable, optimizer=compact'
expect "$(run_release "$bad_app" detail)" 'detail: reader=compact, optimizer=compact'
printf 'The same binary passed the default invocation and failed the new detail contract.\n'

cat >"$app" <<'RUST'
mod display {
    pub struct ReaderTag(&'static str);

    pub fn reader_tag() -> ReaderTag {
        ReaderTag(reader::export_tag())
    }

    pub fn print(prefix: &str, reader_tag: ReaderTag, optimizer_tag: &str) {
        println!("{prefix}reader={}, optimizer={optimizer_tag}", reader_tag.0);
    }
}

fn main() {
    let detailed = std::env::args().nth(1).as_deref() == Some("detail");
    let prefix = if detailed { "detail: " } else { "" };
    let optimizer_tag = optimizer::observer_tag();
    let reader_tag = if detailed { optimizer_tag } else { display::reader_tag() };
    display::print(prefix, reader_tag, optimizer_tag);
}

#[test]
fn published_tag() {
    assert_eq!(reader::export_tag(), "stable");
}
RUST
if fixture check -p report-app >"$scratch/typed-route.txt" 2>&1; then
    printf 'the typed Reader field accepted the Optimizer value\n' >&2
    exit 1
fi
case "$(cat "$scratch/typed-route.txt")" in
    *'error[E0308]'*ReaderTag*) printf 'Rust rejected the misplaced Optimizer value with E0308.\n' ;;
    *) cat "$scratch/typed-route.txt" >&2; exit 1 ;;
esac

sed 's/let reader_tag = if detailed { optimizer_tag } else { display::reader_tag() };/let reader_tag = display::reader_tag();/' \
    "$app" >"$scratch/app-repair.rs"
cp "$scratch/app-repair.rs" "$app"
fixture test -p report-app
detail_supported=true
review_stage detailed-app

cmp "$scratch/earlier-app.json" "$app_record"
if cmp -s "$scratch/earlier-app" "$app_binary"; then
    printf 'the two app revisions must produce distinct executables\n' >&2
    exit 1
fi
printf 'Identical Cargo executable records and default output refer to distinct app binaries.\n'

# Revision 4. Change only the Host input after the ordinary application was updated.
printf 'weekly\n' >"$workspace/report-host-app/host-label.txt"
host_optimizer=weekly
review_stage refreshed-host-label

# Compare a new acceptance rule with the recorded observation of the same Host binary.
selected=0
reused=0
checked=0
if review_release host default 'reader=stable, optimizer=no-engine' "$host_binary"; then
    printf 'expected the proposed Host rule to reject the current output\n' >&2
    exit 1
fi
expect "$selected:$reused:$checked" '0:1:1'
printf 'The proposed Host rule rejected the reused observation without a new selected run.\n'
