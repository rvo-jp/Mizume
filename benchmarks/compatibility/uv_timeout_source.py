"""Calibrate typed deadline controls against mutations to uv's real source."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import PIPE, STDOUT, run
from tempfile import TemporaryDirectory

from benchmarks.compatibility.uv_network_timeouts import (
    CONNECT, READ, UPLOAD_READ, matches_deadline, observe_workflow, prepare_workflows,
)


ARCHIVE_SHA256 = "fe61fb3f452d9f78b4872f7560984fc83031aee7cd5c5f3c8d624e69ac390a68"
PUBLISH = "crates/uv/src/commands/publish.rs"
UPLOAD = "crates/uv-publish/src/lib.rs"
CARGO = ["cargo", "+stable", "build", "--locked", "-p", "uv", "--bin", "uv", "--no-default-features", "-j4"]
URI_CLIENT = "client: &upload_client,"
TIMEOUTS = (".read_timeout(environment.http_read_timeout_upload)\n"
            "        .connect_timeout(environment.http_connect_timeout)")


def replace(source, old, new, *, count=1):
    if source.count(old) < count:
        raise ValueError(f"missing source anchor: {old}")
    return source.replace(old, new, count)


def typed_sources(sources):
    publish = sources[PUBLISH]
    upload = sources[UPLOAD]
    publish = replace(publish, "    CheckUrlClient, FormMetadata, PublishError, TrustedPublishResult, check_trusted_publishing,",
                      "    CheckUrlClient, ConnectTimeout, FormMetadata, PublishError, TrustedPublishResult,\n"
                      "    UploadClient, UploadReadTimeout, check_trusted_publishing,")
    publish = replace(publish, "    let upload_client = client_builder",
                      "    let upload_builder = client_builder")
    publish = replace(publish, f'{TIMEOUTS}\n        .client_name("upload")\n        .build();',
                      '.client_name("upload");\n'
                      '    let read = UploadReadTimeout(environment.http_read_timeout_upload);\n'
                      '    let connect = ConnectTimeout(environment.http_connect_timeout);\n'
                      '    let upload_client = UploadClient::build(upload_builder, read, connect);')
    publish = replace(publish, "    let s3_client = client_builder", "    let s3_builder = client_builder")
    publish = replace(publish, f'{TIMEOUTS}\n        .client_name("s3")\n        .build();',
                      '.client_name("s3");\n'
                      '    let s3_client = UploadClient::build(s3_builder, read, connect);')
    publish = replace(publish, "&upload_client,", "upload_client.as_base(),", count=5)
    publish = replace(publish, "client: upload_client.as_base(),", URI_CLIENT)
    publish = replace(publish, "&s3_client,", "s3_client.as_base(),")
    upload = replace(upload, "use std::sync::Arc;", "use std::sync::Arc;\nuse std::time::Duration;")
    upload = replace(upload, "    BaseClient, DEFAULT_MAX_REDIRECTS,", "    BaseClient, BaseClientBuilder, DEFAULT_MAX_REDIRECTS,")
    upload = replace(upload, "/// Context for using a fresh registry client for check URL requests.", """#[derive(Clone, Copy)]
pub struct ConnectTimeout(pub Duration);

#[derive(Clone, Copy)]
pub struct UploadReadTimeout(pub Duration);

pub struct UploadClient(BaseClient);

impl UploadClient {
    pub fn build(builder: BaseClientBuilder<'_>, read: UploadReadTimeout, connect: ConnectTimeout) -> Self {
        Self(builder.read_timeout(read.0).connect_timeout(connect.0).build())
    }

    pub fn as_base(&self) -> &BaseClient {
        &self.0
    }
}

/// Context for using a fresh registry client for check URL requests.""")
    upload = replace(upload, "    pub client: &'a BaseClient,", "    pub client: &'a UploadClient,")
    upload = replace(upload, ".wrap_existing(client);", ".wrap_existing(client.as_base());")
    return {PUBLISH: publish, UPLOAD: upload}


def mutations(original):
    ordinary = original[PUBLISH]
    same_type_swap = (".read_timeout(environment.http_connect_timeout)\n"
                      "        .connect_timeout(environment.http_read_timeout_upload)")
    wrong_client = "client: &oidc_client,"
    typed = typed_sources(original)
    tagged = typed[PUBLISH]
    yield "upstream", original, None
    yield "swap_upload_durations", {**original, PUBLISH: replace(ordinary, TIMEOUTS, same_type_swap)}, None
    yield "reuse_oidc_for_duplicate_check", {**original, PUBLISH: replace(ordinary, URI_CLIENT, wrong_client)}, None
    yield "typed", typed, None
    yield "typed_swap_upload_durations", {
        **typed, PUBLISH: replace(tagged, "build(upload_builder, read, connect)", "build(upload_builder, connect, read)"),
    }, ("expected `UploadReadTimeout`", "expected `ConnectTimeout`")
    yield "typed_reuse_oidc_for_duplicate_check", {**typed, PUBLISH: replace(tagged, URI_CLIENT, wrong_client)}, (
        "expected `&UploadClient`", "found `&BaseClient`",
    )
    yield "typed_wrong_backend_mapping", {
        **typed, UPLOAD: replace(typed[UPLOAD], ".read_timeout(read.0).connect_timeout(connect.0)",
                                 ".read_timeout(connect.0).connect_timeout(read.0)"),
    }, None


def judge(name, observations):
    regressions = {}
    for workflow, phases in observations.items():
        expected_read = READ if workflow == "index" else UPLOAD_READ
        mismatches = []
        for phase, observed in phases.items():
            is_connect = phase == "tls_handshake"
            expected_exit = 1 if workflow == "publish_check" else 2
            assert observed["exit_code"] == expected_exit, observed
            if not matches_deadline(observed, CONNECT if is_connect else expected_read):
                mismatches.append(f"{phase}:deadline")
            if observed["connect_error"] != is_connect:
                mismatches.append(f"{phase}:category")
        if mismatches:
            regressions[workflow] = mismatches
    expected = {
        "swap_upload_durations": {
            "publish": ["tls_handshake:category", "response_headers:deadline"],
            "publish_check": ["tls_handshake:category", "response_headers:deadline"],
        },
        "reuse_oidc_for_duplicate_check": {"publish_check": ["response_headers:deadline"]},
    }
    case = "swap_upload_durations" if name == "typed_wrong_backend_mapping" else name
    assert regressions == expected.get(case, {}), (name, regressions, observations)
    return regressions


def extract_source(root, archive):
    if sha256(archive.read_bytes()).hexdigest() != ARCHIVE_SHA256:
        raise ValueError(f"unexpected source archive: {archive}")
    source = root / "uv"
    source.mkdir()
    run(["tar", "-xzf", archive, "--strip-components=1", "-C", source], check=True)
    return source


def build_source(source):
    env = {**os.environ, "CARGO_PROFILE_DEV_DEBUG": "0", "CARGO_TARGET_DIR": str(source / "target")}
    return run(CARGO, cwd=source, env=env, stdout=PIPE, stderr=STDOUT, text=True, timeout=420)


def study(root, source):
    work = root / "observation"
    work.mkdir()
    workflows = prepare_workflows(work)
    original = {path: (source / path).read_text() for path in (PUBLISH, UPLOAD)}
    outcomes = {}
    for name, files, errors in mutations(original):
        for path, contents in files.items():
            path = source / path
            if path.read_text() != contents:
                path.write_text(contents)
        result = build_source(source)
        if errors:
            assert result.returncode != 0 and "error[E0308]" in result.stdout, (name, result.stdout)
            assert all(error in result.stdout for error in errors), (name, result.stdout)
            outcomes[name] = dict(compiled=False, diagnostics=list(errors))
            continue
        assert result.returncode == 0, (name, result.stdout)
        binary = source / "target/debug/uv"
        observed = {route: observe_workflow(work, binary, workflow) for route, workflow in workflows.items()}
        outcomes[name] = dict(compiled=True, regressions=judge(name, observed), observations=observed)
    return outcomes


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-uv-source-") as path:
        root = Path(path).resolve()
        result = study(root, extract_source(root, args.archive.resolve()))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
