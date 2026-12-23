#!/bin/sh
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
fixture="$here/fixtures/async-admission"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/mizume-async-admission.XXXXXX")
trap 'rm -r -- "$scratch"' EXIT

build_backend() {
    rustc --edition=2024 -D warnings --crate-type rlib "$fixture/backend.rs" \
        -o "$scratch/libbackend.rlib" "$@"
}

build_application() {
    rustc --edition=2024 -D warnings "$fixture/deployment.rs" \
        --extern "backend=$scratch/libbackend.rlib" -o "$scratch/deployment" "$@"
}

expect_rejection() {
    reason=$1
    shift
    if build_application "$@" >"$scratch/diagnostic" 2>&1; then
        printf 'application unexpectedly compiled (%s)\n' "$reason" >&2
        exit 1
    fi
    if ! grep -Fq -- "$reason" "$scratch/diagnostic"; then
        cat "$scratch/diagnostic" >&2
        exit 1
    fi
    printf 'rejected: %s\n' "$reason"
}

rustc --version
build_backend
build_application
"$scratch/deployment"
expect_rejection 'error[E0277]: `impl Future<Output = Found>` cannot be sent' --cfg generic_future
expect_rejection '`&` references cannot be sent unless their referent is `Sync`' --cfg defer_preparation
expect_rejection 'error[E0597]: `key` does not live long enough' --cfg detached

build_backend --cfg revised
build_application --cfg local_only
"$scratch/deployment"
expect_rejection 'error[E0277]: `Rc<usize>` cannot be sent'
