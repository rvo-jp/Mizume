use std::error::Error;
use std::io::{self, Read, Write};
use std::path::Path;

use sha2::{Digest, Sha256};
use tempfile::NamedTempFile;

const BLOCK: u64 = 512;
const MAX_READ: usize = 128 << 20;
const MAX_MEMBERS: usize = 32768;
const MAX_MANIFEST: usize = (4 << 20) - 64;

pub struct BoundedStream<R> {
    input: R,
    extent: u64,
    position: u64,
}

impl<R> BoundedStream<R> {
    pub fn new(input: R, extent: u64) -> Self {
        Self {
            input,
            extent,
            position: 0,
        }
    }

    pub fn into_inner(self) -> R {
        self.input
    }

    pub fn at_expected_end(&self) -> bool {
        self.position == self.extent
    }
}

impl<R: Read> Read for BoundedStream<R> {
    fn read(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        let available = self.extent - self.position;
        let count = bytes.len().min(available as usize + 1);
        let read = self.input.read(&mut bytes[..count])?;
        if read as u64 > available {
            return Err(io::Error::other("gzip expands past the approved extent"));
        }
        self.position += read as u64;
        Ok(read)
    }
}

fn charge(remaining: &mut usize, consumed: u64) -> io::Result<()> {
    *remaining = remaining
        .checked_sub(consumed as usize)
        .ok_or_else(|| io::Error::other("read budget exhausted"))?;
    Ok(())
}

fn octal(field: &[u8]) -> bool {
    let start = field
        .iter()
        .position(|&byte| byte != b' ')
        .unwrap_or(field.len());
    let end = field[start..]
        .iter()
        .position(|&byte| matches!(byte, 0 | b' '))
        .map_or(field.len(), |relative| relative + start);
    start < end
        && field[start..end]
            .iter()
            .all(|byte| (b'0'..=b'7').contains(byte))
        && field[end..].iter().all(|byte| matches!(byte, 0 | b' '))
}

pub fn check_tar(input: &mut BoundedStream<impl Read>) -> Result<Vec<u8>, Box<dyn Error>> {
    let extent = input.extent;
    if extent < 2 * BLOCK || !extent.is_multiple_of(BLOCK) {
        return Err("use a bounded USTAR stream".into());
    }
    let mut archive = tar::Archive::new(input);
    let mut budget = MAX_READ;
    let mut manifest = Vec::new();
    let mut end = 0;
    let mut members = 0;
    let mut window = [0; 32 * 1024];
    for item in archive.entries()?.raw(true) {
        charge(&mut budget, BLOCK)?;
        let mut member = item?;
        let header = member.header();
        let raw = header.as_bytes();
        if header.as_ustar().is_none()
            || ![&raw[100..108], &raw[124..136], &raw[148..156]]
                .into_iter()
                .all(octal)
        {
            return Err("invalid USTAR header".into());
        }
        let size = member.size();
        if size > extent {
            return Err("member size exceeds the archive".into());
        }
        let data_end = member.raw_file_position() + size.div_ceil(BLOCK) * BLOCK;
        if data_end > extent {
            return Err("archive member is incomplete".into());
        }

        let kind = header.entry_type();
        if kind.is_pax_global_extensions() {
            let prefix: &[u8] = match size {
                52 => b"52 comment=",
                76 => b"76 comment=",
                _ => return Err("unsupported global header size".into()),
            };
            if end != 0 {
                return Err("unsupported global header position".into());
            }
            charge(&mut budget, size)?;
            let mut extension = [0; 76];
            let extension = &mut extension[..size as usize];
            member.read_exact(extension)?;
            let last = extension.len() - 1;
            if !extension.starts_with(prefix)
                || extension[last] != b'\n'
                || !extension[11..last]
                    .iter()
                    .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
            {
                return Err("unsupported global header".into());
            }
            manifest.extend_from_slice(b"commit\t");
            manifest.extend_from_slice(&extension[11..]);
        } else {
            let directory = kind.is_dir();
            let symlink = kind.is_symlink();
            if (!kind.is_file() && !directory && !symlink)
                || ((directory || symlink) && size != 0)
                || (symlink && raw[157] == 0)
                || members == MAX_MEMBERS
            {
                return Err("unsupported archive member".into());
            }
            let name = member.path_bytes();
            let name = if directory {
                name.strip_suffix(b"/").unwrap_or(&name)
            } else {
                &name
            };
            let mode = header.mode()?;
            if name.is_empty()
                || mode > 0o7777
                || name.len() > 256
                || !name.iter().all(|byte| (32..=126).contains(byte))
            {
                return Err("invalid manifest metadata".into());
            }
            let code = if directory {
                5
            } else if symlink {
                2
            } else {
                0
            };
            write!(&mut manifest, "{code}\t{mode}\t{size}\t")?;
            manifest.extend_from_slice(name);
            manifest.push(b'\t');
            if kind.is_file() {
                charge(&mut budget, size)?;
                let mut hash = Sha256::new();
                let mut remaining = size;
                while remaining > 0 {
                    let bytes = remaining.min(window.len() as u64) as usize;
                    member.read_exact(&mut window[..bytes])?;
                    hash.update(&window[..bytes]);
                    remaining -= bytes as u64;
                }
                for byte in hash.finalize() {
                    write!(&mut manifest, "{byte:02x}")?;
                }
            } else {
                manifest.push(b'-');
            }
            manifest.push(b'\n');
            if manifest.len() > MAX_MANIFEST {
                return Err(
                    io::Error::new(io::ErrorKind::FileTooLarge, "archive_index_limit").into(),
                );
            }
            members += 1;
        }
        end = data_end;
    }
    let padding = extent - end;
    if !(2 * BLOCK..=16 * 1024).contains(&padding) {
        return Err("invalid archive padding length".into());
    }
    let input = archive.into_inner();
    if input.position != end + BLOCK {
        return Err("missing zero header".into());
    }
    // The logical read budget includes the original end-header read and the
    // validation of the complete trailer, like the positioned reader.
    charge(&mut budget, BLOCK + padding)?;
    let mut trailer = vec![0; (padding - BLOCK) as usize];
    input.read_exact(&mut trailer)?;
    if trailer.iter().any(|&byte| byte != 0) {
        return Err("invalid archive padding".into());
    }
    Ok(manifest)
}

pub fn publish(output: &Path, manifest: &[u8]) -> Result<(), Box<dyn Error>> {
    let parent = output
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut candidate = NamedTempFile::new_in(parent)?;
    candidate.write_all(manifest)?;
    candidate.persist(output)?;
    Ok(())
}
