mod snapshot;

pub(crate) use snapshot::read as read_snapshot;

use crate::model::Graph;
use sha2::{Digest, Sha256};
#[cfg(unix)]
use std::os::unix::fs::MetadataExt;
use std::{
    fs::{self, File, OpenOptions, TryLockError},
    io::{self, BufReader, BufWriter, Write},
    path::{Path, PathBuf},
};

pub struct Store {
    path: PathBuf,
    _lock: File,
    version: SnapshotVersion,
}

#[derive(PartialEq, Eq)]
enum SnapshotVersion {
    Missing,
    #[cfg(unix)]
    Present {
        device: u64,
        inode: u64,
        bytes: u64,
        modified: (i64, i64),
        changed: (i64, i64),
        sha256: [u8; 32],
    },
    Unknown,
}

impl SnapshotVersion {
    fn read(path: &Path) -> io::Result<Self> {
        let Some(metadata) = regular_file_metadata(path)? else {
            return Ok(Self::Missing);
        };
        // A same-size write can share the file's change timestamp on Linux.
        let digest = file_digest(&mut File::open(path)?)?;
        let version = Self::from_metadata(&metadata, digest);
        if !regular_file_metadata(path)?
            .is_some_and(|latest| Self::from_metadata(&latest, digest) == version)
        {
            return Err(io::Error::other("the saved snapshot changed while reading"));
        }
        Ok(version)
    }

    #[cfg(unix)]
    fn from_metadata(metadata: &fs::Metadata, sha256: [u8; 32]) -> Self {
        Self::Present {
            device: metadata.dev(),
            inode: metadata.ino(),
            bytes: metadata.len(),
            modified: (metadata.mtime(), metadata.mtime_nsec()),
            changed: (metadata.ctime(), metadata.ctime_nsec()),
            sha256,
        }
    }

    #[cfg(not(unix))]
    fn from_metadata(_: &fs::Metadata, _: [u8; 32]) -> Self {
        Self::Unknown
    }
}

pub(crate) enum SaveError {
    SnapshotChanged,
    Io(io::Error),
}

impl Store {
    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn directory(&self) -> &Path {
        parent(&self.path)
    }

    pub fn open(path: &Path) -> io::Result<Self> {
        let Some(name) = snapshot_name(path) else {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "snapshot needs a name ending in .spg.json",
            ));
        };
        let directory = parent(path).canonicalize()?;
        let lock_path = directory.join(".mizume.lock");
        regular_file_metadata(&lock_path)?;
        let lock = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .open(lock_path)?;
        lock.try_lock().map_err(|error| match error {
            TryLockError::WouldBlock => io::Error::new(
                io::ErrorKind::WouldBlock,
                "another Mizume session holds this directory",
            ),
            TryLockError::Error(error) => error,
        })?;

        let path = directory.join(name);
        Ok(Self {
            path,
            _lock: lock,
            version: SnapshotVersion::Unknown,
        })
    }

    pub fn load_initial(&mut self) -> io::Result<Graph> {
        let version = SnapshotVersion::read(&self.path)?;
        let graph = self.load()?;
        if SnapshotVersion::read(&self.path)? != version {
            return Err(io::Error::other("the saved snapshot changed while opening"));
        }
        self.version = version;
        Ok(graph)
    }

    pub fn load(&self) -> io::Result<Graph> {
        match load_snapshot(&self.path) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(Graph::default()),
            result => result,
        }
    }

    pub(crate) fn is_current(&self, committed: &Graph) -> bool {
        self.current_version(committed)
            .is_ok_and(|version| version.is_some())
    }

    fn current_version(&self, committed: &Graph) -> io::Result<Option<SnapshotVersion>> {
        let version = SnapshotVersion::read(&self.path)?;
        if version != SnapshotVersion::Unknown && version == self.version {
            return Ok(Some(version));
        }
        // An equivalent rewrite (for example formatting) can preserve the base.
        // Check the file version again after reading it.
        let current = self.load()? == *committed && SnapshotVersion::read(&self.path)? == version;
        Ok(current.then_some(version))
    }

    pub(crate) fn save(&mut self, committed: &Graph, candidate: &Graph) -> Result<(), SaveError> {
        let temp = stage_snapshot(&self.path, candidate).map_err(SaveError::Io)?;
        let staged = temp.as_file().metadata().map_err(SaveError::Io)?;
        let digest =
            file_digest(&mut temp.reopen().map_err(SaveError::Io)?).map_err(SaveError::Io)?;
        let version = self
            .current_version(committed)
            .map_err(SaveError::Io)?
            .ok_or(SaveError::SnapshotChanged)?;
        let file = if version == SnapshotVersion::Missing {
            temp.persist_noclobber(&self.path).map_err(|error| {
                if error.error.kind() == io::ErrorKind::AlreadyExists {
                    SaveError::SnapshotChanged
                } else {
                    SaveError::Io(error.error)
                }
            })?
        } else {
            temp.persist(&self.path)
                .map_err(|error| SaveError::Io(error.error))?
        };
        // Treat edits to the written file before recording its stamp as uncertain.
        self.version = file
            .metadata()
            .ok()
            .filter(|saved| {
                saved.len() == staged.len()
                    && staged
                        .modified()
                        .is_ok_and(|modified| saved.modified().is_ok_and(|now| now == modified))
            })
            .as_ref()
            .map_or(SnapshotVersion::Unknown, |saved| {
                SnapshotVersion::from_metadata(saved, digest)
            });
        Ok(())
    }
}

fn file_digest(file: &mut File) -> io::Result<[u8; 32]> {
    let mut digest = Sha256::new();
    io::copy(file, &mut digest)?;
    Ok(digest.finalize().into())
}

pub(crate) fn save_snapshot(path: &Path, graph: &Graph) -> io::Result<()> {
    stage_snapshot(path, graph)?.persist(path)?;
    Ok(())
}

fn stage_snapshot(path: &Path, graph: &Graph) -> io::Result<tempfile::NamedTempFile> {
    let mut temp = tempfile::NamedTempFile::new_in(parent(path))?;
    {
        let mut writer = BufWriter::new(temp.as_file_mut());
        snapshot::write(&mut writer, graph)?;
        writeln!(writer)?;
        writer.flush()?;
    }
    temp.as_file().sync_all()?;
    Ok(temp)
}

pub(crate) fn fingerprint(graph: &Graph) -> io::Result<String> {
    let mut digest = Sha256::new();
    {
        let mut buffer = BufWriter::new(&mut digest);
        serde_json::to_writer(&mut buffer, graph).map_err(io::Error::other)?;
        buffer.flush()?;
    }
    Ok(format!("{:x}", digest.finalize()))
}

pub fn load_snapshot(path: &Path) -> io::Result<Graph> {
    regular_file_metadata(path)?;
    read_snapshot(BufReader::new(File::open(path)?))
}

pub fn parent(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
}

pub(crate) fn snapshot_name(path: &Path) -> Option<&std::ffi::OsStr> {
    path.file_name().filter(|name| {
        name.to_str()
            .is_some_and(|s| s.ends_with(".spg.json") && s != ".spg.json")
    })
}

fn regular_file_metadata(path: &Path) -> io::Result<Option<fs::Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(metadata) if metadata.is_file() => Ok(Some(metadata)),
        Ok(_) => Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "expected a regular file",
        )),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_in_place_edits_with_the_same_size_and_mtime() {
        let project = tempfile::tempdir().unwrap();
        let path = project.path().join("program.spg.json");
        let mut store = Store::open(&path).unwrap();
        let initial = store.load_initial().unwrap();
        let committed = Graph {
            revision: 1,
            ..initial.clone()
        };
        assert!(store.save(&initial, &committed).is_ok());
        let saved = fs::read_to_string(&path).unwrap();
        let changed = saved.replacen("\"revision\": 1", "\"revision\": 2", 1);
        assert_ne!(saved, changed);
        let file = OpenOptions::new().write(true).open(&path).unwrap();
        let modified = file.metadata().unwrap().modified().unwrap();
        fs::write(&path, &changed).unwrap();
        file.set_modified(modified).unwrap();
        // Model a filesystem that gave both writes the same timestamp.
        store.version = SnapshotVersion::from_metadata(
            &file.metadata().unwrap(),
            Sha256::digest(saved.as_bytes()).into(),
        );
        assert!(!store.is_current(&committed));
        assert!(matches!(
            store.save(&committed, &initial),
            Err(SaveError::SnapshotChanged)
        ));
        assert_eq!(fs::read_to_string(&path).unwrap(), changed);
    }
}
