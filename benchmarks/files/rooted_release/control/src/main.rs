use sha2::{Digest, Sha256};
use std::io::{self, Read, Write};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::{env, fs, process};

use rustix::fs::{Mode, OFlags};

const MAX_LIST: u64 = 1024 * 1024;
const MAX_FILE: usize = 128 * 1024;
const MAX_ENTRIES: usize = 4096;
const MAX_READ: usize = 32 * 1024 * 1024;

type Failure = (i32, Option<&'static str>);
const BAD_PIN: Failure = (64, Some("invalid_manifest_approval"));
const MISMATCH: Failure = (65, Some("tree_mismatch"));
const READ_ERROR: Failure = (74, Some("read_failed"));
const OUTPUT_ERROR: Failure = (74, None);

fn digest(raw: &[u8]) -> Option<[u8; 32]> {
    if raw.len() != 64 {
        return None;
    }
    let mut result = [0; 32];
    for (pair, out) in raw.chunks_exact(2).zip(&mut result) {
        *out = ((pair[0] as char).to_digit(16)? * 16 + (pair[1] as char).to_digit(16)?) as u8;
    }
    Some(result)
}

fn relative_path(raw: &[u8]) -> Option<&Path> {
    if raw.is_empty()
        || raw.len() >= 1024
        || raw.iter().any(|b| !(32..=126).contains(b) || *b == b'\\')
        || raw
            .split(|b| *b == b'/')
            .any(|part| matches!(part, b"" | b"." | b".."))
    {
        return None;
    }
    let name = std::str::from_utf8(raw).ok()?;
    Some(Path::new(name))
}

#[cfg(target_os = "linux")]
fn open_leaf(root: &fs::File, path: &Path) -> io::Result<fs::File> {
    use rustix::fs::{ResolveFlags, openat2};

    let file = openat2(
        root,
        path,
        OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NONBLOCK | OFlags::NOCTTY,
        Mode::empty(),
        ResolveFlags::BENEATH | ResolveFlags::NO_SYMLINKS | ResolveFlags::NO_XDEV,
    )?;
    Ok(fs::File::from(file))
}

#[cfg(target_os = "macos")]
fn open_leaf(root: &fs::File, path: &Path) -> io::Result<fs::File> {
    use std::ffi::CString;
    use std::os::fd::{AsRawFd, FromRawFd};

    // Darwin's fcntl.h. Keep the kernel's scoped lookup and hard-link restriction.
    const O_RESOLVE_BENEATH: i32 = 0x1000;
    const O_UNIQUE: i32 = 0x2000;
    const O_NOFOLLOW_ANY: i32 = 0x20000000;
    let name = CString::new(path.as_os_str().as_encoded_bytes())?;
    let flags = libc::O_RDONLY
        | libc::O_CLOEXEC
        | libc::O_NONBLOCK
        | libc::O_NOCTTY
        | O_RESOLVE_BENEATH
        | O_NOFOLLOW_ANY
        | O_UNIQUE;
    // The path and root descriptor live through the system call.
    let fd = unsafe { libc::openat(root.as_raw_fd(), name.as_ptr(), flags) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    // An openat success transfers ownership of a new, independent descriptor.
    Ok(unsafe { fs::File::from_raw_fd(fd) })
}

fn refused_path(error: io::Error) -> Failure {
    if matches!(
        error.raw_os_error(),
        Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP | libc::EXDEV)
    ) {
        return MISMATCH;
    }
    #[cfg(target_os = "macos")]
    if error.raw_os_error() == Some(libc::ENOTCAPABLE) {
        return MISMATCH;
    }
    READ_ERROR
}

fn close(file: fs::File) -> Result<(), Failure> {
    use std::os::fd::IntoRawFd;
    // File relinquishes the descriptor and this call consumes it exactly once.
    if unsafe { libc::close(file.into_raw_fd()) } == 0 {
        Ok(())
    } else {
        Err(READ_ERROR)
    }
}

fn verify_leaf(
    root: &fs::File,
    root_device: u64,
    path: &Path,
    contents: &mut [u8],
    expected: [u8; 32],
) -> Result<(), Failure> {
    let mut file = open_leaf(root, path).map_err(refused_path)?;
    let info = file.metadata().map_err(|_| READ_ERROR)?;
    if !info.is_file()
        || info.dev() != root_device
        || info.nlink() != 1
        || info.len() != contents.len() as u64
    {
        return Err(MISMATCH);
    }
    file.read_exact(contents).map_err(|error| {
        if error.kind() == io::ErrorKind::UnexpectedEof {
            MISMATCH
        } else {
            READ_ERROR
        }
    })?;
    if file.read(&mut [0]).map_err(|_| READ_ERROR)? != 0 {
        return Err(MISMATCH);
    }
    close(file)?;
    if Sha256::digest(contents).as_ref() == expected {
        Ok(())
    } else {
        Err(MISMATCH)
    }
}

fn run(args: [PathBuf; 3], matched: &mut usize) -> Result<(), Failure> {
    let [directory, list, approval] = args;
    let approval_text = approval.as_os_str().as_encoded_bytes();
    let approved_digest = digest(approval_text).ok_or(BAD_PIN)?;
    let input = fs::File::open(&list).map_err(|_| OUTPUT_ERROR)?;
    let mut manifest = Vec::new();
    input
        .take(MAX_LIST + 1)
        .read_to_end(&mut manifest)
        .map_err(|_| OUTPUT_ERROR)?;
    if manifest.len() as u64 > MAX_LIST {
        return Err((65, None));
    }
    if Sha256::digest(&manifest).as_ref() != approved_digest {
        return Err(MISMATCH);
    }
    let header = manifest.get(..73).ok_or(MISMATCH)?;
    if !header.starts_with(b"tree-v1\t")
        || header[72] != b'\n'
        || digest(&header[8..72]).is_none()
        || manifest.len() == 73
    {
        return Err(MISMATCH);
    }
    if directory.as_os_str().len() >= 1024 {
        return Err(READ_ERROR);
    }
    let root = fs::File::from(
        rustix::fs::open(
            &directory,
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .map_err(|_| READ_ERROR)?,
    );
    let root_device = root.metadata().map_err(|_| READ_ERROR)?.dev();
    let mut previous = &b""[..];
    let mut size = 0;
    let mut contents = vec![0; MAX_FILE];
    for line in manifest[73..].split_inclusive(|c| *c == b'\n') {
        let line = line.strip_suffix(b"\n").ok_or(MISMATCH)?;
        let mut fields = line.splitn(3, |c| *c == b'\t');
        let (Some(expected), Some(amount), Some(name)) =
            (fields.next().and_then(digest), fields.next(), fields.next())
        else {
            return Err(MISMATCH);
        };
        if *matched == MAX_ENTRIES
            || name <= previous
            || amount.is_empty()
            || (amount.len() > 1 && amount.starts_with(b"0"))
            || !amount.iter().all(u8::is_ascii_digit)
        {
            return Err(MISMATCH);
        }
        let length: usize = std::str::from_utf8(amount)
            .ok()
            .and_then(|number| number.parse().ok())
            .ok_or(MISMATCH)?;
        if length > MAX_FILE || size + length + *matched + 1 > MAX_READ {
            return Err(MISMATCH);
        }
        let path = relative_path(name).ok_or(MISMATCH)?;
        verify_leaf(&root, root_device, path, &mut contents[..length], expected)?;
        previous = name;
        size += length;
        *matched += 1;
    }
    close(root)?;
    let archive = std::str::from_utf8(&header[8..72]).map_err(|_| MISMATCH)?;
    let approval = std::str::from_utf8(approval_text).map_err(|_| BAD_PIN)?;
    let report = format!("tree-audit\t1\t{archive}\t{approval}\t{matched}\t{size}\n");
    io::stdout()
        .lock()
        .write_all(report.as_bytes())
        .map_err(|_| OUTPUT_ERROR)
}

fn main() {
    const USAGE: &str = "Usage: tree-content-audit ROOT MANIFEST EXPECTED_SHA256";
    let args: Vec<_> = env::args_os().skip(1).map(PathBuf::from).collect();
    if args == [PathBuf::from("--help")] {
        println!("{USAGE}");
        return;
    }
    let Ok(args) = args.try_into() else {
        eprintln!("{USAGE}");
        process::exit(64);
    };
    let mut matched = 0;
    if let Err((code, diagnostic)) = run(args, &mut matched) {
        match diagnostic {
            Some("tree_mismatch" | "read_failed") => {
                eprintln!(
                    "{{\"error\":\"{}\",\"matched\":{matched}}}",
                    diagnostic.unwrap()
                );
            }
            Some(error) => eprintln!("{{\"error\":\"{error}\"}}"),
            None => {}
        }
        process::exit(code);
    }
}
