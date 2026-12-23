#!/bin/sh
set -eu

extraction_provider() {
    write_manifest extract-model report-model "$1"
    printf '\n[dependencies]\n%s\n' "$2" >>"$release/extract-model/Cargo.toml"
}

extraction_old_provider() {
    extraction_provider 1.0.0 'report-codec = { path = "../extract-codec" }'
    cp "$fixture/model.rs" "$release/extract-model/src/lib.rs"
    printf '\nmod display;\nuse report_codec::render;\n' >>"$release/extract-model/src/lib.rs"
}

extraction_reexport() {
    extraction_provider 1.1.0 'report-core = { path = "../extract-core-new" }'
    printf 'pub use report_core::ReportId;\n' >"$release/extract-model/src/lib.rs"
}

extraction_codec() {
    write_manifest extract-codec report-codec "$1"
    printf '\n[dependencies]\nreport-core = { path = "../%s" }\n' "$2" \
        >>"$release/extract-codec/Cargo.toml"
    printf '%s\n' "$3" >"$release/extract-codec/src/lib.rs"
}

extraction_cargo() {
    cargo "$@" --offline --manifest-path "$release/extract-client/Cargo.toml"
}

extraction_reject() {
    if extraction_cargo check --quiet >"$release/extract-error" 2>&1; then
        echo "expected Cargo to reject $1" >&2
        return 1
    fi
    grep -F "$2" "$release/extract-error"
}

extraction_observe() {
    extraction_cargo generate-lockfile --quiet
    extraction_cargo run --locked --quiet >"$release/extract-output"
    cmp "$release/extract-baseline" "$release/extract-output"
    extraction_cargo tree --locked --edges normal --duplicates >"$release/extract-tree"
}

extraction_expect_cores() {
    case "$1" in
        one) ! grep -q '^report-core v' "$release/extract-tree" ;;
        two)
            grep -F 'report-core v1.0.0' "$release/extract-tree"
            grep -F 'report-core v2.0.0' "$release/extract-tree"
            ;;
        *) return 1 ;;
    esac
}

extraction_advance() {
    case "$1" in
        codec) extraction_codec 1.1.0 extract-core-new 'pub use report_core::render;' ;;
        facade) extraction_reexport ;;
        *) return 1 ;;
    esac
}

extraction_choose_first() {
    for candidate in facade codec; do
        extraction_old_provider
        extraction_codec 1.0.0 extract-core-old "$codec_body"
        extraction_advance "$candidate"
        extraction_observe
        if extraction_expect_cores one; then
            first=$candidate
            printf 'First cutover under the one-Core policy: %s\n' "$first"
            return
        fi
        extraction_expect_cores two
        printf 'Candidate %s reached the external caller but selected two Core generations.\n' "$candidate"
    done
    echo 'no permitted first cutover' >&2
    return 1
}

replay_extraction() {
    for package in core-old core-new codec model client; do
        mkdir -p "$release/extract-$package/src"
    done
    write_manifest extract-core-old report-core 1.0.0
    printf 'pub const PREFIX: &str = "R";\n' >"$release/extract-core-old/src/lib.rs"
    cp "$fixture/extraction-render.rs" "$release/extract-codec/src/render.rs"
    cp "$fixture/extraction-display.rs" "$release/extract-model/src/display.rs"
    codec_body='use report_core::PREFIX;
mod render;
pub use render::render;'
    extraction_codec 1.0.0 extract-core-old "$codec_body"
    extraction_old_provider

    write_manifest extract-client external-report-client 1.0.0
    cat >>"$release/extract-client/Cargo.toml" <<'TOML'

[dependencies]
report-model = { path = "../extract-model" }
report-codec = { path = "../extract-codec" }
TOML
    cp "$fixture/extraction-client.rs" "$release/extract-client/src/main.rs"
    cp "$release/extract-client/Cargo.toml" "$release/extract-client-manifest"
    extraction_cargo generate-lockfile --quiet
    extraction_cargo run --locked --quiet >"$release/extract-baseline"
    test "$(wc -l <"$release/extract-baseline" | tr -d ' ')" = 256

    # Move the type and keep the foreign Display impl at the façade.
    write_manifest extract-core-new report-core 2.0.0
    cat "$release/extract-core-old/src/lib.rs" "$fixture/model.rs" \
        >"$release/extract-core-new/src/lib.rs"
    cp "$release/extract-core-new/src/lib.rs" "$release/extract-plain-core.rs"
    extraction_reexport
    printf 'report-codec = { path = "../extract-codec" }\n' >>"$release/extract-model/Cargo.toml"
    printf 'mod display;\nuse report_codec::render;\n' >>"$release/extract-model/src/lib.rs"
    extraction_reject 'the façade Display implementation' 'error[E0117]'

    # Move the impl intact but keep its call into codec.
    extraction_reexport
    cp "$fixture/extraction-display.rs" "$release/extract-core-new/src/display.rs"
    printf '\nmod display;\nuse report_codec::render;\n' >>"$release/extract-core-new/src/lib.rs"
    printf '\n[dependencies]\nreport-codec = { path = "../extract-codec" }\n' \
        >>"$release/extract-core-new/Cargo.toml"
    extraction_codec 1.1.0 extract-core-new "$codec_body"
    extraction_reject 'the same-core normal cycle' 'cyclic package dependency'

    # Installing two generations of Core removes that cycle.
    extraction_codec 1.0.0 extract-core-old "$codec_body"
    extraction_observe
    extraction_expect_cores two
    printf 'The unchanged external caller passed through the split Core generations.\n'

    # Lower the exact rendering implementation with its original prefix input.
    write_manifest extract-core-new report-core 2.0.0
    cp "$release/extract-plain-core.rs" "$release/extract-core-new/src/lib.rs"
    cp "$fixture/extraction-render.rs" "$release/extract-core-new/src/render.rs"
    printf '\nmod display;\nmod render;\npub use render::render;\n' \
        >>"$release/extract-core-new/src/lib.rs"
    extraction_choose_first
    case "$first" in
        codec) extraction_advance facade ;;
        facade) extraction_advance codec ;;
    esac
    extraction_observe
    extraction_expect_cores one
    test "$first" = codec

    # A different format can still type-check and satisfy the caller's local equality.
    old_core_source="$release/extract-core-new/src/lib.rs"
    cp "$old_core_source" "$release/verified-core.rs"
    sed 's/"R"/"S"/' "$release/verified-core.rs" >"$old_core_source"
    extraction_cargo check --locked --quiet
    extraction_cargo run --locked --quiet >"$release/extract-drift"
    if cmp -s "$release/extract-baseline" "$release/extract-drift"; then
        echo 'expected a formatting change with the same Rust types' >&2
        return 1
    fi
    test "$(head -n 1 "$release/extract-drift")" = S-000
    printf 'The same caller compiled and ran after the formatting prefix changed.\n'
    cp "$release/verified-core.rs" "$old_core_source"
    extraction_observe
    extraction_expect_cores one
    cmp "$fixture/extraction-client.rs" "$release/extract-client/src/main.rs"
    cmp "$release/extract-client-manifest" "$release/extract-client/Cargo.toml"
    printf 'Codec first and then the facade preserved all 256 external outputs with one Core.\n'
}
