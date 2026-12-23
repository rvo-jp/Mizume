#!/bin/sh
set -eu
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
scratch=$(mktemp -d)
trap 'rm -r -- "$scratch"' EXIT
cp -R "$source_dir"/Cargo.toml "$source_dir"/Cargo.lock "$source_dir"/api \
    "$source_dir"/host "$source_dir"/supplier "$scratch"
cd "$scratch"

case "$(uname -s)" in
    Darwin) extension=dylib ;;
    Linux) extension=so ;;
    *) printf '%s\n' 'This replay supports macOS and Linux.' >&2; exit 1 ;;
esac

old_toolchain=${1-}
new_toolchain=${2-}
mkdir artifacts

build() {
    toolchain=$1
    shift
    if [ -n "$toolchain" ]; then
        cargo "+$toolchain" build --locked "$@"
    else
        cargo build --locked "$@"
    fi
}

build_host() {
    name=$1
    toolchain=$2
    shift 2
    build "$toolchain" --target-dir host-target -p report-host "$@"
    cp host-target/debug/report-host "artifacts/$name"
}

build_supplier() {
    name=$1
    toolchain=$2
    shift 2
    build "$toolchain" --target-dir supplier-target -p report-plugin "$@"
    cp "supplier-target/debug/libreport_plugin.$extension" "artifacts/$name.$extension"
}

build_host old-host "$old_toolchain"
build_supplier old-plugin "$old_toolchain"
build_supplier extended-plugin "$new_toolchain" --features details
build_supplier wide-input-plugin "$new_toolchain" --features details,wide-input
build_supplier changed-count-plugin "$new_toolchain" --features details,changed-count
build_host new-host "$new_toolchain" --features details
build_supplier reserved-old-plugin "$old_toolchain" --features reserved-slot
build_supplier reserved-new-plugin "$new_toolchain" --features reserved-slot,details
build_host reserved-host "$new_toolchain" --features reserved-slot

old="$scratch/artifacts/old-host"
new="$scratch/artifacts/new-host"
baseline="$scratch/artifacts/old-plugin.$extension"
extended="$scratch/artifacts/extended-plugin.$extension"
wide="$scratch/artifacts/wide-input-plugin.$extension"
changed="$scratch/artifacts/changed-count-plugin.$extension"

test "$("$old" "$baseline")" = 'count=256'
test "$("$old" "$extended")" = 'count=256'
"$old" "$baseline" --all-inputs > baseline.txt
"$old" "$extended" --all-inputs > extended.txt
cmp baseline.txt extended.txt
printf '%s\n' 'The old host got the same results for all 256 inputs.'

expected=$(printf '%s\n' 'count=256' 'details=510')
test "$("$new" "$extended")" = "$expected"
status=0
"$new" "$baseline" > missing-tail.log 2>&1 || status=$?
test "$status" -eq 2
grep -F 'too many fields' missing-tail.log
printf '%s\n' 'The new host rejected the old layout despite the optional accessor.'

reserved="$scratch/artifacts/reserved-host"
expected=$(printf '%s\n' 'count=256' 'details=unavailable')
test "$("$reserved" "$scratch/artifacts/reserved-old-plugin.$extension")" = "$expected"
expected=$(printf '%s\n' 'count=256' 'details=510')
test "$("$reserved" "$scratch/artifacts/reserved-new-plugin.$extension")" = "$expected"
printf '%s\n' 'Both suppliers loaded when the capability query was part of the original ABI.'

status=0
"$old" "$wide" > rejection.log 2>&1 || status=$?
test "$status" -eq 2
grep -Fq 'ABI rejected' rejection.log
printf '%s\n' 'The old host rejected the changed input layout before calling it.'

test "$("$old" "$changed")" = 'count=257'
printf '%s\n' 'The old host loaded the compatible layout with changed counting behavior.'
