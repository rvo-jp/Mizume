#!/bin/sh
set -eu

scratch=$(mktemp -d)
trap 'rm -r -- "$scratch"' EXIT
cd "$scratch"

cat > Cargo.toml <<'TOML'
[workspace]
members = ["body", "metadata", "transport"]
resolver = "3"

[package]
name = "report"
version = "0.1.0"
edition = "2024"
publish = false

[dependencies]
body = { path = "body" }
metadata = { path = "metadata" }
transport = { path = "transport" }
TOML

for member in body metadata transport; do
    mkdir -p "$member/src"
    cat > "$member/Cargo.toml" <<TOML
[package]
name = "$member"
version = "0.1.0"
edition = "2024"
publish = false
TOML
done

mkdir -p src
cat > src/lib.rs <<'RUST'
pub fn export(bytes: &[u8]) -> Vec<Vec<u8>> {
    transport::frames(bytes)
}

#[test]
fn keep_every_byte_within_the_receiver_limit() {
    let bytes: Vec<_> = body::bytes().into_iter().chain(metadata::bytes()).collect();
    let frames = export(&bytes);
    assert_eq!(frames.concat(), bytes);
    let largest = frames.iter().map(Vec::len).max().unwrap_or(0);
    assert!(largest <= 80, "receiver rejected frame with {largest} bytes");
}
RUST

revise() {
    cat > body/src/lib.rs <<RUST
pub fn bytes() -> Vec<u8> {
    vec![b'B'; $1]
}
RUST
    cat > metadata/src/lib.rs <<RUST
pub fn bytes() -> Vec<u8> {
    vec![b'M'; $2]
}
RUST
    if [ "$3" = split ]; then
        cat > transport/src/lib.rs <<'RUST'
pub fn frames(bytes: &[u8]) -> Vec<Vec<u8>> {
    bytes.chunks(80).map(<[u8]>::to_vec).collect()
}
RUST
    else
        cat > transport/src/lib.rs <<'RUST'
pub fn frames(bytes: &[u8]) -> Vec<Vec<u8>> {
    vec![bytes.to_vec()]
}
RUST
    fi
}

revise 40 0 single
cargo generate-lockfile --offline --quiet

observe() {
    revise "$2" "$3" "$4"
    cargo check --workspace --offline --locked --quiet || return 1
    if output=$(cargo test --workspace --offline --locked --quiet 2>&1); then
        echo "$1 passed"
    else
        case "$output" in
            *'receiver rejected frame with 88 bytes'*) echo "$1 failed: frame limit exceeded" ;;
            *) printf '%s\n' "$output" >&2; return 1 ;;
        esac
    fi
}

observed=$(
    observe none 40 0 single
    observe A 64 0 single
    observe B 40 24 single
    observe C 40 0 split
    observe AB 64 24 single
    observe AC 64 0 split
    observe BC 40 24 split
    observe ABC 64 24 split
)
expected='none passed
A passed
B passed
C passed
AB failed: frame limit exceeded
AC passed
BC passed
ABC passed'
printf '%s\n' "$observed"
test "$observed" = "$expected"
