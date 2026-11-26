//! Check required C entry names on an existing native library without calling it.
use super::{Host, inspect, probe_io, project_header};
use crate::{
    kernel::{Outcome, failure},
    native::{ExternalLibrary, external_library, file_digest},
    store::parent,
};
use serde_json::{Value, json};
use std::{ffi::OsStr, fs::File, io::Write, path::Path, process::Stdio};

pub(crate) fn check(
    header: &Path,
    image: ExternalLibrary<'_>,
    symbols: &[String],
) -> Outcome<Value> {
    let host = Host::required()?;
    let directory = parent(header).canonicalize().map_err(probe_io)?;
    let name = header
        .file_name()
        .and_then(OsStr::to_str)
        .ok_or_else(|| failure("invalid_c_header_path", None, "select a public .h file"))?;
    let source = project_header(&directory, name)?;
    let header_sha256 = file_digest(&source)?;
    inspect(&directory, name, symbols)?;
    let staged = external_library::stage(image)?;
    let work = tempfile::tempdir().map_err(probe_io)?;
    let probe = work.path().join("link.c");
    write_probe(&probe, host, symbols)?;
    let output = work.path().join(format!("link{}", host.library_suffix()));
    let mut clang = super::super::clang_command();
    clang
        .args(["-std=c17", "-nostdlib"])
        .args(if host.is_linux() {
            &["-shared", "-fPIC", "-Wl,-z,defs"][..]
        } else {
            &["-dynamiclib"][..]
        })
        .arg(&probe)
        .arg(&staged.library.artifact.binary)
        .arg("-o")
        .arg(output)
        .current_dir(work.path())
        .stdin(Stdio::null());
    let compiled = clang
        .output()
        .map_err(|error| failure("backend_unavailable", None, error.to_string()))?;
    if !compiled.status.success() {
        return Err(failure(
            "c_header_link_failed",
            None,
            String::from_utf8_lossy(&compiled.stderr),
        ));
    }
    staged.require_match()?;
    if file_digest(&source)? != header_sha256 {
        return Err(failure(
            "c_header_changed",
            None,
            "the public header changed during the linkage check",
        ));
    }
    let mut receipt = json!({"linked_symbols":symbols,"header_sha256":header_sha256,
                              "library_sha256":staged.fingerprint.sha256});
    if let Some(bundle) = staged.fingerprint.runtime_bundle_sha256 {
        receipt["runtime_bundle_sha256"] = json!(bundle);
    }
    Ok(receipt)
}

fn write_probe(probe: &Path, host: Host, symbols: &[String]) -> Outcome<()> {
    let mut file = File::create(probe).map_err(probe_io)?;
    let prefix = host.symbol_prefix();
    for (index, symbol) in symbols.iter().enumerate() {
        // Distinct source identifiers bind to the exact public names. The
        // driver only takes addresses, leaving the prototypes to Clang's probe.
        writeln!(
            file,
            "extern void mizume_link_{index}(void) __asm__(\"{prefix}{symbol}\");"
        )
        .map_err(probe_io)?;
    }
    let mut anchor = "mizume_link_addresses".to_owned();
    while symbols.contains(&anchor) {
        anchor.push('_');
    }
    writeln!(
        file,
        "__attribute__((used)) static void (*const {anchor}[])(void) = {{"
    )
    .map_err(probe_io)?;
    for index in 0..symbols.len() {
        writeln!(file, "    &mizume_link_{index},").map_err(probe_io)?;
    }
    writeln!(file, "}};").map_err(probe_io)
}
