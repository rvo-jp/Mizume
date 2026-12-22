#!/bin/sh
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
fixture="$here/fixtures/deployment"
sandbox=$(mktemp -d "${TMPDIR:-/tmp}/mizume-promotion-reuse.XXXXXX")
trap 'rm -r -- "$sandbox"' EXIT
export CARGO_TARGET_DIR="$sandbox/target"
snapshot="$sandbox/snapshot"
store="$sandbox/store"
common="$sandbox/common"
optimizer="$sandbox/report-optimizer"

host_target=$(rustc -vV | sed -n 's/^host: //p')
cargo build --quiet --locked --manifest-path "$here/Cargo.toml" \
    --bin cargo-promote-dependency --target "$host_target" --target-dir "$sandbox/tool-target"
promoter="$sandbox/tool-target/$host_target/debug/cargo-promote-dependency"
export CARGO_HOME="$sandbox/cargo-home"

mkdir -p "$snapshot" "$store" "$common"
cp -R "$fixture/report-engine" "$fixture/report-format" "$common/"
cat >"$common/Cargo.toml" <<'TOML'
[workspace]
members = ["report-engine", "report-format"]
resolver = "3"
TOML
cp -R "$fixture/report-optimizer" "$optimizer"
cp -R "$fixture/report-reader" "$fixture/report-app" "$fixture/report-host-app" "$snapshot/"

commit_fixture() {
    repo=$1
    git -C "$repo" add .
    git -C "$repo" -c core.hooksPath=/dev/null -c commit.gpgsign=false \
        -c user.name='Local replay' -c user.email='replay@example.invalid' commit -qm "$2"
    git -C "$repo" rev-parse HEAD
}

use_git_dependency() {
    manifest=$1
    name=$2
    url=$3
    awk -v old="path = \"../$name\"" -v new="git = \"file://$url\"" '
        index($0, old) {
            start = index($0, old)
            $0 = substr($0, 1, start - 1) new substr($0, start + length(old))
        }
        { print }
    ' "$manifest" >"$sandbox/manifest.toml"
    cp "$sandbox/manifest.toml" "$manifest"
}

git -C "$common" init -q
commit_fixture "$common" 'Report format and engine' >/dev/null
use_git_dependency "$optimizer/Cargo.toml" report-format "$common"
git -C "$optimizer" init -q
commit_fixture "$optimizer" 'Legacy optimizer' >/dev/null

# The executable probe and ordinary Cargo test share the existing assertion.
for product in report-app report-host-app; do
    use_git_dependency "$snapshot/$product/Cargo.toml" report-optimizer "$optimizer"
    source="$snapshot/$product/src/main.rs"
    sed '/^#\[test\]$/d
/^fn main() {/a\
    published_tag();
' "$source" >"$sandbox/probe.rs"
    printf '\n#[test]\nfn report_contract() { published_tag(); }\n' >>"$sandbox/probe.rs"
    cp "$sandbox/probe.rs" "$source"
done
use_git_dependency "$snapshot/report-app/Cargo.toml" report-format "$common"
use_git_dependency "$snapshot/report-reader/Cargo.toml" report-format "$common"

for product in report-app report-host-app; do
    cargo generate-lockfile --quiet --manifest-path "$snapshot/$product/Cargo.toml"
    cargo test --quiet --locked --offline --manifest-path "$snapshot/$product/Cargo.toml"
    cp "$snapshot/$product/Cargo.lock" "$sandbox/$product.original.lock"
done

write_request() {
    cat >"$sandbox/request.json" <<JSON
{
  "package": "report-optimizer",
  "revision": "$1",
  "assemblies": [
    { "name": "report-host-app", "probe": "report-host-app", "action": "advance" },
    { "name": "report-app", "probe": "report-app", "action": "advance" }
  ]
}
JSON
}

ordinary_update() {
    control="$sandbox/conventional-$1"
    cp -R "$snapshot" "$control"
    for product in report-host-app report-app; do
        cargo update --quiet --manifest-path "$control/$product/Cargo.toml" \
            -p report-optimizer --precise "$2"
    done
}

ordinary_test() {
    cargo test --quiet --locked --offline --manifest-path "$control/$1/Cargo.toml"
}

sed 's@/common" }@/common", features = ["compact-if-linked"] }@' \
    "$optimizer/Cargo.toml" >"$sandbox/optimizer.toml"
cp "$sandbox/optimizer.toml" "$optimizer/Cargo.toml"
bad=$(commit_fixture "$optimizer" 'Request compact format whenever linked')
ordinary_update first "$bad"
ordinary_test report-host-app
if ordinary_test report-app >"$sandbox/ordinary-failure.txt" 2>&1; then
    echo 'expected the normal-role product contract to fail' >&2
    exit 1
fi
case "$(cat "$sandbox/ordinary-failure.txt")" in
    *'left: "compact"'*'right: "stable"'*) ;;
    *) cat "$sandbox/ordinary-failure.txt" >&2; exit 1 ;;
esac
write_request "$bad"
if "$promoter" "$snapshot" "$sandbox/request.json" "$store" >"$sandbox/denied.txt" 2>&1; then
    echo 'the incompatible candidate produced a promotion' >&2
    exit 1
fi
case "$(cat "$sandbox/denied.txt")" in
    *'report-app: cargo run failed'*'left: "compact"'*'right: "stable"'*) ;;
    *) cat "$sandbox/denied.txt" >&2; exit 1 ;;
esac
test -z "$(ls -A "$store")"
for product in report-app report-host-app; do
    cmp "$snapshot/$product/Cargo.lock" "$sandbox/$product.original.lock"
done
printf 'First revision: normal-role contract failed in both Cargo and promotion.\n'

sed 's/\["compact-if-linked"\]/["compact-if-linked", "compat"]/' \
    "$optimizer/Cargo.toml" >"$sandbox/optimizer.toml"
cp "$sandbox/optimizer.toml" "$optimizer/Cargo.toml"
sed 's/format::report_tag()/format::compact_tag()/' \
    "$optimizer/src/lib.rs" >"$sandbox/optimizer.rs"
cp "$sandbox/optimizer.rs" "$optimizer/src/lib.rs"
fixed=$(commit_fixture "$optimizer" 'Choose compact only inside the optimizer')
ordinary_update second "$fixed"
ordinary_test report-host-app
ordinary_test report-app
write_request "$fixed"
candidate=$("$promoter" "$snapshot" "$sandbox/request.json" "$store")
test -f "$candidate/promotion.json"
for product in report-app report-host-app; do
    cmp "$candidate/$product/Cargo.lock" "$control/$product/Cargo.lock"
    cmp "$snapshot/$product/Cargo.lock" "$sandbox/$product.original.lock"
done
test "$(cargo run --quiet --locked --offline --manifest-path "$candidate/report-app/Cargo.toml")" = 'reader=stable, optimizer=compact'
test "$(cargo run --quiet --locked --offline --manifest-path "$candidate/report-host-app/Cargo.toml")" = 'reader=stable, optimizer=no-engine'
printf 'Second revision: both promoted locks matched ordinary Cargo, with both deployment contracts preserved.\n'
