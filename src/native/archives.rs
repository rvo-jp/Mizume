//! Stage the exact static archives selected by typed C imports.
use super::host::Host;
use crate::digest::encode_sha256;
use crate::{
    kernel::{Outcome, failure},
    model::{Graph, Id},
};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    env,
    fs::{self, File},
    io::{Read, Write},
    path::{Path, PathBuf},
    process::Command,
};

const ARCHIVE_ROOT: &str = "MIZUME_NATIVE_ARCHIVES";
const ARCHIVE_HEADER: &[u8; 8] = b"!<arch>\n";
// Both Mach-O universal headers encode their magic in big-endian order.
const UNIVERSAL_MAGICS: [[u8; 4]; 2] = [[0xca, 0xfe, 0xba, 0xbe], [0xca, 0xfe, 0xba, 0xbf]];

/// Pack the validated native object with stable member names and archive metadata.
pub(super) fn pack_object(object: &Path, directory: &Path) -> Outcome<PathBuf> {
    let host = Host::required()?;
    let member = "provider.o";
    let name = "provider.a";
    fs::rename(object, directory.join(member)).map_err(super::output_failure)?;
    let mut command = if host.is_linux() {
        let mut ar = Command::new("ar");
        ar.args(["-rcsD", name, member]);
        ar
    } else {
        let mut libtool = Command::new("libtool");
        libtool.args(["-static", "-D", "-o", name, member]);
        libtool
    };
    let completed = command
        .current_dir(directory)
        .output()
        .map_err(|error| failure("backend_unavailable", None, error.to_string()))?;
    if !completed.status.success() {
        return Err(failure(
            "static_archive_failed",
            None,
            String::from_utf8_lossy(&completed.stderr),
        ));
    }
    Ok(directory.join(name))
}

pub(super) struct Import<'a> {
    pub(super) origin: Id,
    pub(super) digest: &'a str,
    pub(super) symbol: &'a str,
}

pub(super) fn stage<'a>(
    graph: &'a Graph,
    imports: &BTreeSet<Id>,
    extra: impl IntoIterator<Item = Import<'a>>,
    destination: &Path,
    reserved_symbols: &[&str],
) -> Outcome<Vec<PathBuf>> {
    let mut extra = extra.into_iter().peekable();
    if imports.is_empty() && extra.peek().is_none() {
        return Ok(Vec::new());
    }
    let host = Host::required()?;
    let first = imports
        .first()
        .copied()
        .or_else(|| extra.peek().map(|item| item.origin));
    let mut archives = BTreeMap::<&str, Vec<(Id, &str)>>::new();
    let mut wanted: BTreeSet<_> = reserved_symbols.iter().copied().collect();
    for &id in imports {
        let source = graph
            .native_archive(id)
            .expect("linked C imports have verified archive declarations");
        let digest = source.digest(host).ok_or_else(|| {
            failure(
                "native_archive_target_unavailable",
                id,
                format!(
                    "select an authorized static archive for {}",
                    serde_json::json!(host)
                ),
            )
        })?;
        for symbol in graph.nodes[&id].native_symbols() {
            archives.entry(digest).or_default().push((id, symbol));
            wanted.insert(symbol);
        }
    }
    for Import {
        origin,
        digest,
        symbol,
    } in extra
    {
        archives.entry(digest).or_default().push((origin, symbol));
        wanted.insert(symbol);
    }
    let root = env::var_os(ARCHIVE_ROOT)
        .map(PathBuf::from).filter(|path| path.is_absolute())
        .ok_or_else(|| failure("native_archives_unavailable", first,
            format!("set {ARCHIVE_ROOT} to the absolute directory containing the authorized static archives")))?;
    let mut staged = Vec::new();
    let mut defined = BTreeMap::<&str, BTreeSet<&str>>::new();
    for (&digest, expected) in &archives {
        let id = expected[0].0;
        let name = format!("{digest}.a");
        let source = root.join(&name);
        let out = destination.join(name);
        let out = if copy_checked(&source, &out, digest, id)? {
            archive_slice(&out, id)?
        } else {
            out
        };
        let symbols = archive_symbols(host, &out, id)?;
        for symbol in String::from_utf8_lossy(&symbols.stdout)
            .lines()
            .filter_map(|line| line.strip_prefix(host.symbol_prefix()))
            .filter_map(|symbol| wanted.get(symbol).copied())
        {
            defined.entry(symbol).or_default().insert(digest);
        }
        staged.push(out);
    }
    if let Some(symbol) = reserved_symbols
        .iter()
        .find(|&&symbol| defined.contains_key(symbol))
    {
        return Err(failure(
            "native_runtime_symbol_conflict",
            first,
            format!("a pinned archive defines {symbol}, reserved by generated code"),
        ));
    }
    for (&digest, expected) in &archives {
        for &(id, symbol) in expected {
            match defined.get(symbol) {
                Some(owners) if owners.len() == 1 && owners.contains(digest) => {}
                Some(owners) if owners.contains(digest) => {
                    return Err(failure(
                        "ambiguous_native_symbol",
                        id,
                        format!("more than one pinned archive defines {symbol}"),
                    ));
                }
                _ => {
                    return Err(failure(
                        "missing_native_symbol",
                        id,
                        format!("the pinned archive does not define {symbol}"),
                    ));
                }
            }
        }
    }
    Ok(staged)
}

fn archive_symbols(host: Host, archive: &Path, id: Id) -> Outcome<std::process::Output> {
    let inspect = |native_only| {
        let mut command = host.archive_nm();
        if native_only {
            command.arg("--no-llvm-bc");
        }
        command
            .arg(archive)
            .output()
            .map_err(|error| failure("native_archive_inspection_failed", id, error.to_string()))
    };
    let mut symbols = inspect(false)?;
    // A Rust archive can contain native Mach-O and LLVM metadata newer than Apple's reader.
    if !symbols.status.success() && host.macos_architecture().is_some() {
        symbols = inspect(true)?;
    }
    if !symbols.status.success() {
        return Err(failure(
            "native_archive_inspection_failed",
            id,
            "the native symbol table could not be read",
        ));
    }
    Ok(symbols)
}

// Return whether the pinned file has a Mach-O universal container.
fn copy_checked(source: &Path, destination: &Path, digest: &str, id: Id) -> Outcome<bool> {
    if !fs::symlink_metadata(source).is_ok_and(|info| info.is_file()) {
        return Err(failure(
            "native_archive_unavailable",
            id,
            format!("expected a regular archive file {digest}.a"),
        ));
    }
    let inspect =
        |error: std::io::Error| failure("native_archive_read_failed", id, error.to_string());
    let mut archive = File::open(source).map_err(inspect)?;
    let mut header = [0; ARCHIVE_HEADER.len()];
    let invalid_archive = || {
        failure(
            "invalid_native_archive",
            id,
            "provide a self-contained static archive",
        )
    };
    archive
        .read_exact(&mut header)
        .map_err(|_| invalid_archive())?;
    let universal = UNIVERSAL_MAGICS
        .iter()
        .any(|magic| header.starts_with(magic));
    if &header != ARCHIVE_HEADER && !universal {
        return Err(invalid_archive());
    }
    let write_error =
        |error: std::io::Error| failure("native_archive_staging_failed", id, error.to_string());
    let mut output = File::create(destination).map_err(write_error)?;
    output.write_all(&header).map_err(write_error)?;
    let mut hash = Sha256::new();
    hash.update(header);
    let mut bytes = [0; 64 * 1024];
    loop {
        let count = archive.read(&mut bytes).map_err(inspect)?;
        if count == 0 {
            break;
        }
        hash.update(&bytes[..count]);
        output.write_all(&bytes[..count]).map_err(write_error)?;
    }
    if encode_sha256(hash.finalize().into()) != digest {
        return Err(failure(
            "native_archive_digest_mismatch",
            id,
            "the staged archive differs from its SHA-256 declaration",
        ));
    }
    Ok(universal)
}

fn archive_slice(universal: &Path, id: Id) -> Outcome<PathBuf> {
    let Some(arch) = Host::current().and_then(Host::macos_architecture) else {
        return Err(failure(
            "native_archive_target_unavailable",
            id,
            "select a static archive for the current host",
        ));
    };
    let output = universal.with_extension("slice.a");
    let selected = Command::new("lipo")
        .args(["-thin", arch])
        .arg(universal)
        .arg("-output")
        .arg(&output)
        .output()
        .map_err(|error| failure("native_archive_inspection_failed", id, error.to_string()))?;
    if !selected.status.success() {
        return Err(failure(
            "native_archive_target_unavailable",
            id,
            format!(
                "could not extract the {arch} archive: {}",
                String::from_utf8_lossy(&selected.stderr).trim()
            ),
        ));
    }
    let mut header = [0; ARCHIVE_HEADER.len()];
    if !File::open(&output)
        .and_then(|mut file| file.read_exact(&mut header))
        .is_ok_and(|()| &header == ARCHIVE_HEADER)
    {
        return Err(failure(
            "invalid_native_archive",
            id,
            "the universal file must contain a self-contained static archive for this target",
        ));
    }
    Ok(output)
}
