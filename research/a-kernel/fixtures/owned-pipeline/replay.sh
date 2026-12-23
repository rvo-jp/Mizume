#!/bin/sh
set -eu
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
scratch=$(mktemp -d)
trap 'rm -r -- "$scratch"' EXIT
cd "$scratch"

cargo build --locked --manifest-path "$source_dir/Cargo.toml" --target-dir "$scratch/target"
generate="$scratch/target/debug/report-assembly"

run_report() {
    REPORT_DECLARATIONS="$scratch/$1.rs" REPORT_ASSEMBLY="$scratch/$2.rs" \
        rustc --edition 2024 -D warnings "$source_dir/cases/run.rs" -o report
    ./report
}

cp "$source_dir/cases/job.rs" initial.rs
cp "$source_dir/cases/manual.rs" manual.rs
"$generate" initial.rs Job Report > generated.rs
rustfmt --edition 2024 generated.rs
initial=$(run_report initial generated)
test "$initial" = 'R:2:[3, 4, 5]:3'
test "$initial" = "$(run_report initial manual)"

sed -e 's/manifest: Manifest) -> Report/manifest: Manifest, count: Count) -> Report/' \
    -e 's/Report(details)/Report(format!("{details}:{}", count.0))/' initial.rs > revised.rs
cat >> revised.rs <<'RUST'

pub struct Count(usize);

fn count(rows: &Rows, style: &Style) -> Count {
    Count(rows.0.len() + usize::from(style.0 == 'R'))
}
RUST
"$generate" revised.rs Job Report > revised-generated.rs
rustfmt --edition 2024 revised-generated.rs
revised=$(run_report revised revised-generated)
test "$revised" = 'R:2:[3, 4, 5]:3:4'

sed 's/manifest(job: \&Job)/manifest(job: \&Job, _rows: \&Rows)/' initial.rs > cycle.rs
rustc --edition 2024 --crate-type lib -A dead_code cycle.rs
if "$generate" cycle.rs Job Report > declined.rs 2> cycle.log; then
    printf '%s\n' 'The cyclic ownership plan was unexpectedly accepted.' >&2
    exit 1
fi
test ! -s declined.rs
grep -F 'dependency or ownership cycle' cycle.log
grep -Fq 'rows before manifest (produces Rows)' cycle.log
grep -Fq 'manifest before rows (borrow input before moving input . raw)' cycle.log

sed -e 's/^fn manifest(job: &Job) -> Manifest {/pub fn manifest(job: \&Job, rows: \&Rows) -> Manifest {/' \
    -e 's/Manifest(job.raw.0.len())/manifest_from_style(\&job.style, rows)/' initial.rs > projected.rs
cat >> projected.rs <<'RUST'

fn manifest_from_style(style: &Style, rows: &Rows) -> Manifest {
    Manifest(rows.0.len() + usize::from(style.0 == 'R'))
}
RUST
cat > projected-manual.rs <<'RUST'
pub fn assemble_report(input: Job) -> Report {
    let rows_value = rows(input.raw, &input.index);
    let manifest_value = manifest_from_style(&input.style, &rows_value);
    let layout_value = layout(input.style, input.index);
    finish(layout_value, rows_value, manifest_value)
}
RUST
"$generate" projected.rs Job Report > projected-generated.rs
rustfmt --edition 2024 projected-generated.rs
projected=$(run_report projected projected-generated)
test "$projected" = 'R:2:[3, 4, 5]:4'
test "$projected" = "$(run_report projected projected-manual)"
grep -Fq 'self::manifest_from_style(&input.style' projected-generated.rs

sed '/^pub fn manifest(/a\
    eprintln!("keeping the wrapper has an observable effect");
' projected.rs > observable-wrapper.rs
if "$generate" observable-wrapper.rs Job Report > declined.rs 2> wrapper.log; then
    printf '%s\n' 'A wrapper with other work was unexpectedly ignored.' >&2
    exit 1
fi
test ! -s declined.rs
grep -F 'more than one source for Manifest' wrapper.log

sed '/^    raw: RawRows,$/a\
    backup: RawRows,
' initial.rs > ambiguous.rs
if "$generate" ambiguous.rs Job Report > declined.rs 2> ambiguity.log; then
    printf '%s\n' 'Two candidate input fields were unexpectedly accepted.' >&2
    exit 1
fi
test ! -s declined.rs
grep -F 'more than one source for RawRows' ambiguity.log

if REPORT_DECLARATIONS="$scratch/initial.rs" REPORT_ASSEMBLY="$scratch/generated.rs" \
    rustc --edition 2024 --cfg drop_job "$source_dir/cases/run.rs" -o report > drop.log 2>&1; then
    printf '%s\n' 'rustc unexpectedly accepted partial moves from the Drop type.' >&2
    exit 1
fi
grep -Fq 'error[E0509]' drop.log
printf '%s\n' 'rustc rejected the same partial moves once the input implemented Drop.'
printf '%s\n' "$initial" "$revised" "$projected"
