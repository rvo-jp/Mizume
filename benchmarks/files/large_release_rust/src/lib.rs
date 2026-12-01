use std::error::Error;
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::Path;

use sha2::{Digest, Sha256};
use tempfile::NamedTempFile;

const BLOCK: u64 = 512;
const MAX_READ: usize = 128 << 20;
const MAX_ARCHIVE: u64 = 1 << 30;
const MAX_MEMBERS: usize = 32768;
const MAX_MANIFEST: usize = (4 << 20) - 64;

struct BoundedFile {
    input: File,
    remaining: usize,
}

impl Read for BoundedFile {
    fn read(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        if self.remaining == 0 && !bytes.is_empty() {
            return Err(io::Error::other("read budget exhausted"));
        }
        let limit = bytes.len().min(self.remaining);
        let read = self.input.read(&mut bytes[..limit])?;
        self.remaining -= read;
        Ok(read)
    }
}

impl Seek for BoundedFile {
    fn seek(&mut self, position: SeekFrom) -> io::Result<u64> {
        self.input.seek(position)
    }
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

pub fn check_tar(input: File) -> Result<Vec<u8>, Box<dyn Error>> {
    let metadata = input.metadata()?;
    let extent = metadata.len();
    if !metadata.is_file() || extent > MAX_ARCHIVE || !extent.is_multiple_of(BLOCK) {
        return Err("use a bounded regular USTAR file".into());
    }
    let mut archive = tar::Archive::new(BoundedFile {
        input,
        remaining: MAX_READ,
    });
    let mut manifest = Vec::new();
    let mut end = 0;
    let mut members = 0;
    let mut window = [0; 32 * 1024];
    for item in archive.entries_with_seek()?.raw(true) {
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
    let mut input = archive.into_inner();
    input.seek(SeekFrom::Start(end))?;
    let mut trailer = vec![0; padding as usize];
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
