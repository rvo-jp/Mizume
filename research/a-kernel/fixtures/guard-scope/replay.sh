#!/bin/sh
set -eu
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
scratch=$(mktemp -d)
trap 'rm -r -- "$scratch"' EXIT
cd "$scratch"

cargo build --locked --manifest-path "$source_dir/Cargo.toml" --target-dir "$scratch/target"
rewrite="$scratch/target/debug/report-guard-rewrite"

observe() {
    REPORT_ROUTES_FILE="$scratch/$1.rs" rustc --edition 2024 -D warnings \
        "$source_dir/cases/observe.rs" -o report
    ./report > "$1.txt"
}

cp "$source_dir/cases/routes.rs" baseline.rs
observe baseline
"$rewrite" baseline.rs > planned.rs
observe planned
cmp baseline.txt planned.txt
test "$(grep -Fc 'crate::validate(value)?;' planned.rs)" -eq 1
grep -Fq '帳票プレビューの受付。' planned.rs

sed '/^pub fn preview/,/^}/ {
    /crate::validate(value)?;/d
}' baseline.rs > without-entry.rs
sed '/^fn emit/,/^}/ {
    /crate::validate(value)?;/d
}' baseline.rs > without-shared.rs
observe without-entry
observe without-shared
cmp baseline.txt without-entry.txt
cmp baseline.txt without-shared.txt

sed '/^fn emit/,/^}/ {
    /crate::validate(value)?;/d
}' without-entry.rs > combined.rs
observe combined
grep -Fx 'preview 10 Err(Rejected)' baseline.txt
grep -Fx 'preview 10 Ok(()) published=10' combined.txt
if "$rewrite" combined.rs > invalid-output.rs 2> invalid.log; then
    printf '%s\n' 'An unvalidated public handler was unexpectedly accepted.' >&2
    exit 1
fi
test ! -s invalid-output.rs
grep -F 'visible work at emit can precede validation' invalid.log

sed '/^pub fn preview/,/^}/ {
    /crate::validate(value)?;/a\
    crate::attempt(trace);
}' baseline.rs > observable.rs
observe observable
"$rewrite" observable.rs > observable-planned.rs
observe observable-planned
cmp observable.txt observable-planned.txt
test "$(grep -Fc 'crate::validate(value)?;' observable-planned.rs)" -eq 2

sed '/^pub fn preview/,/^}/ {
    /crate::validate(value)?;/d
}' observable.rs > delayed.rs
observe delayed
grep -Fx 'preview 10 Err(Rejected) previewed' delayed.txt

cp "$source_dir/cases/typed.rs" typed.rs
observe typed
cmp observable.txt typed.txt

sed 's/emit(value, trace)/emit(value.saturating_add(1), trace)/' baseline.rs > changed-value.rs
if "$rewrite" changed-value.rs > invalid-output.rs 2> invalid.log; then
    printf '%s\n' 'A handler that changes the input was unexpectedly accepted.' >&2
    exit 1
fi
test ! -s invalid-output.rs
grep -F 'the tail call must keep the original input' invalid.log
