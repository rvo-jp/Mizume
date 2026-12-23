#!/bin/sh
set -eu
case "$(cargo sqlx --version)" in
    'sqlx-cli 0.8.6'|'sqlx-cli-sqlx 0.8.6') ;;
    *) printf '%s\n' 'This replay uses sqlx-cli 0.8.6.' >&2; exit 1 ;;
esac

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
scratch=$(mktemp -d)
trap 'rm -r -- "$scratch"' EXIT
cp -R "$source_dir"/Cargo.toml "$source_dir"/Cargo.lock \
    "$source_dir"/checker "$source_dir"/reader "$source_dir"/writer "$scratch"
cd "$scratch"
export CARGO_TARGET_DIR="$scratch/target"

mkdir -p recorded/reader recorded/writer recorded/reader-text
sqlite3 old.db 'CREATE TABLE reports (id INTEGER PRIMARY KEY, title TEXT NOT NULL, units INTEGER NOT NULL DEFAULT 42);'
sqlite3 default.db 'CREATE TABLE reports (id INTEGER PRIMARY KEY, title TEXT NOT NULL, units INTEGER NOT NULL DEFAULT 43);'
sqlite3 rename.db 'CREATE TABLE reports (id INTEGER PRIMARY KEY, title TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 42);'
sqlite3 type.db "CREATE TABLE reports (id INTEGER PRIMARY KEY, title TEXT NOT NULL, units TEXT NOT NULL DEFAULT '42');"

prepare() (
    product=$1
    database=$2
    shift 2
    cd "$scratch/$product"
    DATABASE_URL="sqlite://$scratch/$database.db" \
        cargo sqlx prepare "$@" -- --locked -p "report-$product"
)

for product in reader writer; do
    prepare "$product" old
    cp "$product"/.sqlx/query-*.json "recorded/$product"
done

SQLX_OFFLINE=true cargo build --locked -p report-reader -p report-writer
cargo build --locked -p sqlx-report-evidence
cargo test --locked -p sqlx-report-evidence

replay() {
    "$CARGO_TARGET_DIR/debug/sqlx-report-evidence" "$1.db" recorded/reader recorded/writer
}

expected=$(printf '%s\n' 'reader same=2 changed=0 unavailable=0' \
    'writer same=2 changed=0 unavailable=0' 'describe calls=3')
test "$(replay old)" = "$expected"
test "$(replay default)" = "$expected"
printf '%s\n' "$expected"

expected=$(printf '%s\n' 'reader same=1 changed=0 unavailable=1' \
    'writer same=2 changed=0 unavailable=0' 'describe calls=3')
test "$(replay rename)" = "$expected"
printf '%s\n' "$expected"

for database in old default; do
    for product in reader writer; do
        prepare "$product" "$database" --check
    done
done
prepare writer rename --check
if prepare reader rename --check > rename-reader.log 2>&1; then
    printf '%s\n' 'The regular reader check unexpectedly passed.' >&2
    exit 1
fi
grep -F 'no such column: units' rename-reader.log

for database in old default; do
    test "$("$CARGO_TARGET_DIR/debug/report-writer" "sqlite://$scratch/$database.db")" = Daily
done
old_output=$("$CARGO_TARGET_DIR/debug/report-reader" "sqlite://$scratch/old.db")
new_output=$("$CARGO_TARGET_DIR/debug/report-reader" "sqlite://$scratch/default.db")
test "$old_output" = Daily:42
test "$new_output" = Daily:43
printf '%s\n' "$old_output" "$new_output"

if "$CARGO_TARGET_DIR/debug/report-writer" "sqlite://$scratch/rename.db" legacy > legacy.log 2>&1; then
    printf '%s\n' 'The unrecorded query unexpectedly passed.' >&2
    exit 1
fi
grep -F 'no such column: units' legacy.log

if prepare reader type --check > type-reader.log 2>&1; then
    printf '%s\n' 'The old reader metadata unexpectedly matched the new column type.' >&2
    exit 1
fi
grep -F 'one or more query files differ' type-reader.log
prepare reader type
cp reader/.sqlx/query-*.json recorded/reader-text

expected=$(printf '%s\n' 'reader same=1 changed=1 unavailable=0' \
    'reader-text same=2 changed=0 unavailable=0' 'describe calls=2')
test "$("$CARGO_TARGET_DIR/debug/sqlx-report-evidence" type.db recorded/reader recorded/reader-text)" = "$expected"
printf '%s\n' "$expected"
