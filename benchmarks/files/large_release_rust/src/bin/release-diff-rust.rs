use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use flate2::bufread::GzDecoder;
use sha2::{Digest, Sha256};
use tar_digests_rust::{BoundedStream, check_tar, publish};

const MANIFEST_LIMIT: usize = 64 << 10;
const COMPRESSED_LIMIT: u64 = 32 << 20;
const EXPANSION_LIMIT: usize = 128 << 20;
const WINDOW: usize = 32768;
const REPORT_LIMIT: usize = 5 << 20;
const HELP: &str = "Usage: release-diff OLD_SUMS OLD_PIN OLD_NAME OLD_GZIP NEW_SUMS NEW_PIN NEW_NAME NEW_GZIP REPORT";

#[derive(Debug)]
struct Reject(&'static str, i32);

fn invalid(error: &'static str) -> Reject {
    Reject(error, 65)
}

fn file_failure(_: io::Error) -> Reject {
    Reject("io_error", 74)
}

fn read_bounded(path: &Path, limit: usize) -> Result<Vec<u8>, Reject> {
    let input = File::open(path).map_err(file_failure)?;
    let mut data = Vec::new();
    input
        .take(limit as u64 + 1)
        .read_to_end(&mut data)
        .map_err(file_failure)?;
    if data.len() > limit {
        return Err(Reject("file_read_limit", 74));
    }
    Ok(data)
}

fn digest_matches(digest: &[u8], expected: &str) -> bool {
    let hex = b"0123456789abcdef";
    expected.len() == 64
        && digest
            .iter()
            .zip(expected.as_bytes().chunks_exact(2))
            .all(|(&byte, pair)| {
                pair[0].to_ascii_lowercase() == hex[usize::from(byte >> 4)]
                    && pair[1].to_ascii_lowercase() == hex[usize::from(byte & 15)]
            })
}

fn stage_approved(path: &Path, expected: &str) -> Result<(File, u64), Reject> {
    let mut input = File::open(path).map_err(file_failure)?;
    let metadata = input.metadata().map_err(file_failure)?;
    if !metadata.is_file() {
        return Err(Reject("io_error", 74));
    }
    let mut remaining = metadata.len();
    if remaining > COMPRESSED_LIMIT {
        return Err(invalid("invalid_source_tar"));
    }
    let mut staging = tempfile::tempfile().map_err(file_failure)?;
    let mut buffer = [0; WINDOW];
    let mut digest = Sha256::new();
    while remaining != 0 {
        let length = remaining.min(WINDOW as u64) as usize;
        let window = &mut buffer[..length];
        input.read_exact(window).map_err(file_failure)?;
        staging
            .write_all(window)
            .map_err(|_| Reject("invalid_source_tar", 74))?;
        digest.update(window);
        remaining -= length as u64;
    }
    drop(input);
    if !digest_matches(&digest.finalize(), expected) {
        return Err(invalid("sha256_mismatch"));
    }

    if metadata.len() < 18 {
        return Err(invalid("invalid_source_tar"));
    }
    let mut trailer = [0; 4];
    staging.seek(SeekFrom::End(-4)).map_err(file_failure)?;
    staging.read_exact(&mut trailer).map_err(file_failure)?;
    let extent = u64::from(u32::from_le_bytes(trailer));
    if extent > EXPANSION_LIMIT as u64 {
        return Err(invalid("invalid_source_tar"));
    }
    staging.rewind().map_err(file_failure)?;
    Ok((staging, extent))
}

fn basename_valid(name: &[u8]) -> bool {
    !name.is_empty()
        && name.len() <= 255
        && name != b"."
        && name != b".."
        && name
            .iter()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
}

fn manifest_hash<'a>(manifest: &'a [u8], asset: &[u8]) -> Result<&'a str, Reject> {
    let mut selected = None;
    let mut repeated = false;
    if !manifest.is_empty() {
        let bytes = manifest.strip_suffix(b"\n").unwrap_or(manifest);
        for row in bytes.split(|&byte| byte == b'\n') {
            if row.len() <= 66
                || row[64] != b' '
                || !matches!(row[65], b' ' | b'*')
                || !row[..64].iter().all(u8::is_ascii_hexdigit)
                || !basename_valid(&row[66..])
            {
                return Err(invalid("invalid_sha256_manifest"));
            }
            if asset == &row[66..] {
                repeated |= selected.is_some();
                selected = Some(std::str::from_utf8(&row[..64]).unwrap());
            }
        }
    }
    if repeated {
        return Err(invalid("manifest_name_duplicate"));
    }
    selected.ok_or_else(|| invalid("manifest_name_not_found"))
}

type Index = BTreeMap<String, Option<(u32, String)>>;

struct Release {
    asset: String,
    sums_digest: String,
    compressed_digest: String,
    entries: Index,
}

fn release(args: &[OsString]) -> Result<Release, Reject> {
    let asset = args[2]
        .to_str()
        .filter(|asset| basename_valid(asset.as_bytes()))
        .ok_or_else(|| invalid("invalid_manifest_name"))?;
    let sums_digest = args[1]
        .to_str()
        .ok_or_else(|| invalid("manifest_approval_mismatch"))?;
    let sums = read_bounded(Path::new(&args[0]), MANIFEST_LIMIT)?;
    if !digest_matches(&Sha256::digest(&sums), sums_digest) {
        return Err(invalid("manifest_approval_mismatch"));
    }
    let compressed_digest = manifest_hash(&sums, asset.as_bytes())?;
    let (staging, extent) = stage_approved(Path::new(&args[3]), compressed_digest)?;
    let decoder = GzDecoder::new(BufReader::with_capacity(WINDOW, staging));
    let mut archive = BoundedStream::new(BufReader::with_capacity(WINDOW, decoder), extent);
    let checked = check_tar(&mut archive);
    io::copy(&mut archive, &mut io::sink()).map_err(|_| invalid("invalid_source_tar"))?;
    if !archive.at_expected_end() {
        return Err(invalid("invalid_source_tar"));
    }
    let decoder = archive.into_inner().into_inner();
    if !decoder
        .into_inner()
        .fill_buf()
        .map_err(file_failure)?
        .is_empty()
    {
        return Err(invalid("invalid_source_tar"));
    }
    let checked = checked.map_err(|error| {
        if error
            .downcast_ref::<io::Error>()
            .is_some_and(|io| io.kind() == io::ErrorKind::FileTooLarge)
        {
            invalid("archive_index_limit")
        } else {
            invalid("invalid_source_tar")
        }
    })?;
    let list = String::from_utf8(checked).unwrap();
    let root = asset
        .strip_suffix(".tar.gz")
        .filter(|base| !base.is_empty())
        .ok_or_else(|| invalid("invalid_archive_list"))?;
    let prefix = format!("{root}/");
    let mut entries = BTreeMap::new();
    for row in list.lines().filter(|row| !row.starts_with("commit\t")) {
        let fields: Vec<_> = row.split('\t').collect();
        let [kind, mode, _, path, digest] = fields.as_slice() else {
            return Err(invalid("invalid_archive_list"));
        };
        let relative = if path == &root && kind == &"5" {
            ""
        } else {
            path.strip_prefix(&prefix)
                .filter(|relative| !relative.is_empty())
                .ok_or_else(|| invalid("invalid_archive_list"))?
        };
        let entry = (kind == &"0").then(|| (mode.parse().unwrap(), digest.to_string()));
        if entries.insert(relative.to_string(), entry).is_some() {
            return Err(invalid("duplicate_archive_path"));
        }
    }
    Ok(Release {
        asset: asset.to_string(),
        sums_digest: sums_digest.to_ascii_lowercase(),
        compressed_digest: compressed_digest.to_ascii_lowercase(),
        entries,
    })
}

fn report(before: &Release, after: &Release) -> Result<Vec<u8>, Reject> {
    let mut output = b"release-diff\t1\n".to_vec();
    for (role, release) in [("old", before), ("new", after)] {
        writeln!(
            output,
            "{role}\t{}\t{}\t{}",
            release.asset, release.sums_digest, release.compressed_digest
        )
        .unwrap();
    }
    let mut old = before.entries.iter().peekable();
    let mut new = after.entries.iter().peekable();
    while old.peek().is_some() || new.peek().is_some() {
        use std::cmp::Ordering;
        let order = match (old.peek(), new.peek()) {
            (Some((left, _)), Some((right, _))) => left.cmp(right),
            (Some(_), None) => Ordering::Less,
            (None, Some(_)) => Ordering::Greater,
            (None, None) => unreachable!(),
        };
        let (key, a, b) = match order {
            Ordering::Equal => {
                let (key, a) = old.next().unwrap();
                let (_, b) = new.next().unwrap();
                (key, a.as_ref(), b.as_ref())
            }
            Ordering::Greater => {
                let (key, b) = new.next().unwrap();
                (key, None, b.as_ref())
            }
            Ordering::Less => {
                let (key, a) = old.next().unwrap();
                (key, a.as_ref(), None)
            }
        };
        match (a, b) {
            (None, None) => {}
            (None, Some(_)) => writeln!(output, "A\t{key}").unwrap(),
            (Some(_), None) => writeln!(output, "D\t{key}").unwrap(),
            (Some((old_mode, old_sha)), Some((new_mode, new_sha))) => {
                let kind = match (old_sha != new_sha, old_mode != new_mode) {
                    (true, false) => "content",
                    (false, true) => "mode",
                    (true, true) => "content+mode",
                    (false, false) => continue,
                };
                writeln!(output, "M\t{kind}\t{key}").unwrap();
            }
        }
        if output.len() > REPORT_LIMIT {
            return Err(invalid("report_limit_exceeded"));
        }
    }
    Ok(output)
}

fn guard_inputs(output: &Path, paths: [&OsString; 4]) -> Result<(), Reject> {
    match fs::symlink_metadata(output) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
        result => {
            result.map_err(file_failure)?;
        }
    }
    let destination = fs::metadata(output).map_err(file_failure)?;
    for input in paths {
        let input = fs::metadata(input).map_err(file_failure)?;
        if (input.dev(), input.ino()) == (destination.dev(), destination.ino()) {
            return Err(invalid("output_input_alias"));
        }
    }
    Ok(())
}

fn compare(args: &[OsString]) -> Result<(), Reject> {
    if args.len() != 9 {
        return Err(Reject("invalid_cli_arguments", 64));
    }
    let left = release(&args[..4])?;
    let right = release(&args[4..8])?;
    let bytes = report(&left, &right)?;
    let output = Path::new(&args[8]);
    guard_inputs(output, [&args[0], &args[3], &args[4], &args[7]])?;
    publish(output, &bytes).map_err(|_| Reject("io_error", 74))
}

fn main() {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() == 1 && args[0] == "--help" {
        println!("{HELP}");
    } else if let Err(Reject(code, status)) = compare(&args) {
        let _ = writeln!(io::stderr().lock(), "{{\"error\":\"{code}\"}}");
        std::process::exit(status);
    }
}
