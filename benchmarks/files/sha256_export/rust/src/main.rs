use sha2::{Digest, Sha256};
use std::ffi::OsStr;
use std::fs::File;
use std::io::{self, Read, Write};
use std::path::Path;

const MAX_BYTES: u64 = 1 << 30;
const HELP: &str = "Usage: sha256-export INPUT OUTPUT EXPECTED_SHA256\n";

#[derive(Clone, Copy)]
enum Failure {
    Usage,
    Limit,
    Mismatch,
    Io,
}

impl From<io::Error> for Failure {
    fn from(_: io::Error) -> Self {
        Self::Io
    }
}

impl Failure {
    fn reject(self) -> ! {
        let (code, detail) = match self {
            Self::Usage => (64, HELP),
            Self::Limit => (65, "{\"error\":\"limit_reached\"}\n"),
            Self::Mismatch => (65, "{\"error\":\"sha256_mismatch\"}\n"),
            Self::Io => (74, "{\"error\":\"io_failed\"}\n"),
        };
        eprint!("{detail}");
        std::process::exit(code)
    }
}

fn parse_digest(arg: &OsStr) -> Result<[u8; 32], Failure> {
    let bytes = arg.as_encoded_bytes();
    if bytes.len() != 64 || !bytes.iter().all(u8::is_ascii_hexdigit) {
        return Err(Failure::Usage);
    }
    let mut digest = [0; 32];
    for (dest, digits) in digest.iter_mut().zip(bytes.chunks_exact(2)) {
        let ascii = std::str::from_utf8(digits).map_err(|_| Failure::Usage)?;
        *dest = u8::from_str_radix(ascii, 16).map_err(|_| Failure::Usage)?;
    }
    Ok(digest)
}

fn closed(file: File) -> io::Result<()> {
    use std::os::fd::IntoRawFd;
    // The consuming conversion transfers the sole owned descriptor to close.
    let status = unsafe { libc::close(file.into_raw_fd()) };
    if status == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

fn read_input(input: &OsStr) -> Result<File, Failure> {
    use std::os::fd::FromRawFd;
    use std::os::unix::fs::OpenOptionsExt;
    if input == "-" {
        // Duplicate stdin for the lifetime of this owned input.
        let fd = unsafe { libc::fcntl(libc::STDIN_FILENO, libc::F_DUPFD_CLOEXEC, 3) };
        return if fd < 0 {
            Err(Failure::Io)
        } else {
            Ok(unsafe { File::from_raw_fd(fd) })
        };
    }
    let file = File::options()
        .read(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(input)?;
    let metadata = file.metadata()?;
    if !metadata.is_file() {
        return Err(Failure::Io);
    }
    if metadata.len() > MAX_BYTES {
        return Err(Failure::Limit);
    }
    Ok(file)
}

fn publish(input: &OsStr, output: &Path, expected: [u8; 32]) -> Result<(), Failure> {
    let mut reader = read_input(input)?;
    let folder = output
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let (mut staged, name) = tempfile::NamedTempFile::new_in(folder)?.into_parts();
    let mut hash = Sha256::new();
    let mut buffer = [0; 32 * 1024];
    let mut available = MAX_BYTES;
    loop {
        let limit = (available + 1).min(buffer.len() as u64) as usize;
        let count = match reader.read(&mut buffer[..limit]) {
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            other => other?,
        };
        if count == 0 {
            break;
        }
        if count as u64 > available {
            return Err(Failure::Limit);
        }
        available -= count as u64;
        hash.update(&buffer[..count]);
        staged.write_all(&buffer[..count])?;
    }
    closed(reader)?;
    if hash.finalize().as_slice() != expected {
        return Err(Failure::Mismatch);
    }
    closed(staged)?;
    if name.persist(output).is_err() {
        std::process::exit(74);
    }
    Ok(())
}

fn main() {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() == 1 && args[0] == "--help" {
        print!("{HELP}");
        return;
    }
    if let [input, output, digest] = args.as_slice() {
        if let Err(error) =
            parse_digest(digest).and_then(|expected| publish(input, Path::new(output), expected))
        {
            error.reject()
        }
    } else {
        Failure::Usage.reject()
    }
}
