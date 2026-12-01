mod snapshot;

pub(crate) use snapshot::read as read_snapshot;

use crate::{
    digest::{Sha256Io, encode_sha256, read_sha256_bytes},
    model::Graph,
};
use serde::{Deserialize, Serialize};
use snapshot::SavedSnapshot;
#[cfg(unix)]
use std::os::unix::fs::MetadataExt;
use std::{
    fs::{self, File, OpenOptions, TryLockError},
    io::{self, BufReader, BufWriter, Write},
    path::{Path, PathBuf},
};

pub struct Store {
    path: PathBuf,
    lease: Option<File>,
    lock_scope: LockScope,
    version: SnapshotVersion,
    applied_operations: Vec<AppliedOperation>,
}

pub(crate) const MAX_APPLIED_OPERATIONS: usize = 64;

pub(crate) struct ApplyIdentity {
    pub(crate) operation_id: String,
    pub(crate) request_sha256: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct AppliedOperation {
    pub(crate) operation_id: String,
    pub(crate) request_sha256: String,
    pub(crate) base_revision: u32,
    pub(crate) revision: u32,
    pub(crate) snapshot_sha256: String,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum LockScope {
    Session,
    Request,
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
        // A same-size write can share the file's change timestamp on Linux.
        let snapshot = Self::read_with(path, |file| Ok(((), read_sha256_bytes(file)?)))?;
        Ok(snapshot.map_or(Self::Missing, |(_, version)| version))
    }

    fn read_with<T>(
        path: &Path,
        read: impl FnOnce(&mut File) -> io::Result<(T, [u8; 32])>,
    ) -> io::Result<Option<(T, Self)>> {
        let Some(metadata) = regular_file_metadata(path)? else {
            return Ok(None);
        };
        let mut file = File::open(path)?;
        let (value, digest) = read(&mut file)?;
        let version = Self::from_metadata(&metadata, digest);
        if Self::from_metadata(&file.metadata()?, digest) != version
            || !regular_file_metadata(path)?
                .is_some_and(|latest| Self::from_metadata(&latest, digest) == version)
        {
            return Err(io::Error::other("the saved snapshot changed while reading"));
        }
        Ok(Some((value, version)))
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

fn lock_directory(directory: &Path) -> io::Result<File> {
    let path = directory.join(".mizume.lock");
    regular_file_metadata(&path)?;
    let lock = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .open(path)?;
    lock.try_lock().map_err(|error| match error {
        TryLockError::WouldBlock => io::Error::new(
            io::ErrorKind::WouldBlock,
            "another Mizume operation holds this directory",
        ),
        TryLockError::Error(error) => error,
    })?;
    Ok(lock)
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
        Self::open_at(path, LockScope::Session)
    }

    pub(crate) fn open_agent(path: &Path) -> io::Result<Self> {
        Self::open_at(path, LockScope::Request)
    }

    fn open_at(path: &Path, lock_scope: LockScope) -> io::Result<Self> {
        let Some(name) = snapshot_name(path) else {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "snapshot needs a name ending in .spg.json",
            ));
        };
        let directory = parent(path).canonicalize()?;
        let lease = (lock_scope == LockScope::Session)
            .then(|| lock_directory(&directory))
            .transpose()?;
        Ok(Self {
            path: directory.join(name),
            lease,
            lock_scope,
            version: SnapshotVersion::Unknown,
            applied_operations: Vec::new(),
        })
    }

    pub(crate) fn holds_session_lock(&self) -> bool {
        self.lock_scope == LockScope::Session
    }

    pub(crate) fn begin_request(&mut self) -> io::Result<bool> {
        if self.lease.is_some() {
            return Ok(false);
        }
        self.lease = Some(lock_directory(self.directory())?);
        Ok(true)
    }

    pub(crate) fn finish_request(&mut self) {
        debug_assert!(self.lock_scope == LockScope::Request);
        self.lease.take();
    }

    pub fn load_initial(&mut self) -> io::Result<Graph> {
        let (snapshot, version) = load_versioned_snapshot(&self.path)?;
        if SnapshotVersion::read(&self.path)? != version {
            return Err(io::Error::other("the saved snapshot changed while opening"));
        }
        self.version = version;
        self.applied_operations = snapshot.applied_operations;
        Ok(snapshot.graph)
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
        // Require both the decoded graph and the exact bytes from that read.
        let (current, decoded) = load_versioned_snapshot(&self.path)?;
        Ok((current.graph == *committed
            && current.applied_operations == self.applied_operations
            && decoded == version)
            .then_some(version))
    }

    pub(crate) fn applied_operation(
        &self,
        operation_id: &str,
    ) -> io::Result<Option<AppliedOperation>> {
        let (snapshot, _) = load_versioned_snapshot(&self.path)?;
        Ok(snapshot
            .applied_operations
            .into_iter()
            .find(|record| record.operation_id == operation_id))
    }

    pub(crate) fn last_operation(&self) -> Option<&AppliedOperation> {
        self.applied_operations.last()
    }

    pub(crate) fn save(
        &mut self,
        committed: &Graph,
        candidate: &Graph,
        operation: Option<&ApplyIdentity>,
    ) -> Result<(), SaveError> {
        if self.lease.is_none() {
            return Err(SaveError::Io(io::Error::other(
                "saving a project requires its write lock",
            )));
        }
        let operations = operation
            .map(|identity| {
                let keep_from = self
                    .applied_operations
                    .len()
                    .saturating_sub(MAX_APPLIED_OPERATIONS - 1);
                let mut records = self.applied_operations[keep_from..].to_vec();
                records.push(AppliedOperation {
                    operation_id: identity.operation_id.clone(),
                    request_sha256: identity.request_sha256.clone(),
                    base_revision: committed.revision,
                    revision: candidate.revision,
                    snapshot_sha256: fingerprint(candidate)?,
                });
                Ok::<_, io::Error>(records)
            })
            .transpose()
            .map_err(SaveError::Io)?;
        let (temp, digest) = stage_snapshot(
            &self.path,
            candidate,
            operations.as_deref().unwrap_or(&self.applied_operations),
        )
        .map_err(SaveError::Io)?;
        let staged = temp.as_file().metadata().map_err(SaveError::Io)?;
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
        if let Some(operations) = operations {
            self.applied_operations = operations;
        }
        Ok(())
    }
}

pub(crate) fn save_snapshot(path: &Path, graph: &Graph) -> io::Result<()> {
    let (temp, _) = stage_snapshot(path, graph, &[])?;
    temp.persist(path)?;
    Ok(())
}

fn stage_snapshot(
    path: &Path,
    graph: &Graph,
    operations: &[AppliedOperation],
) -> io::Result<(tempfile::NamedTempFile, [u8; 32])> {
    let mut temp = tempfile::NamedTempFile::new_in(parent(path))?;
    let mut digest = Sha256Io::new(temp.as_file_mut());
    {
        let mut writer = BufWriter::new(&mut digest);
        snapshot::write(&mut writer, graph, operations)?;
        writeln!(writer)?;
        writer.flush()?;
    }
    let digest = digest.finish();
    temp.as_file().sync_all()?;
    Ok((temp, digest))
}

pub(crate) fn fingerprint(graph: &Graph) -> io::Result<String> {
    let mut digest = Sha256Io::new(io::sink());
    {
        let mut buffer = BufWriter::new(&mut digest);
        serde_json::to_writer(&mut buffer, graph).map_err(io::Error::other)?;
        buffer.flush()?;
    }
    Ok(encode_sha256(digest.finish()))
}

fn load_versioned_snapshot(path: &Path) -> io::Result<(SavedSnapshot, SnapshotVersion)> {
    let snapshot = SnapshotVersion::read_with(path, |file| {
        let mut reader = Sha256Io::new(file);
        let snapshot = snapshot::read_saved(BufReader::new(&mut reader))?;
        Ok((snapshot, reader.finish()))
    })?;
    Ok(snapshot.unwrap_or_else(|| (SavedSnapshot::default(), SnapshotVersion::Missing)))
}

pub(crate) fn load_pinned_snapshot(path: &Path, expected: &str) -> io::Result<Option<Graph>> {
    let (snapshot, version) = load_versioned_snapshot(path)?;
    #[cfg(unix)]
    if let SnapshotVersion::Present { sha256, .. } = version {
        return Ok((encode_sha256(sha256) == expected).then_some(snapshot.graph));
    }
    Err(io::Error::new(
        io::ErrorKind::NotFound,
        "snapshot is unavailable",
    ))
}

pub fn load_snapshot(path: &Path) -> io::Result<Graph> {
    regular_file_metadata(path)?;
    read_snapshot(BufReader::new(File::open(path)?))
}

pub(crate) fn load_merge_snapshot(path: &Path) -> io::Result<Graph> {
    regular_file_metadata(path)?;
    let snapshot = snapshot::read_saved(BufReader::new(File::open(path)?))?;
    if !snapshot.applied_operations.is_empty() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Git merge does not carry durable apply outcomes",
        ));
    }
    Ok(snapshot.graph)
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
    use sha2::{Digest, Sha256};

    #[test]
    fn consistent_snapshot_reads_accept_equivalent_reformatting() {
        let project = tempfile::tempdir().unwrap();
        let path = project.path().join("program.spg.json");
        let expected = Graph {
            revision: 2,
            ..Graph::default()
        };
        save_snapshot(&path, &expected).unwrap();
        let mut store = Store::open(&path).unwrap();
        let graph = store.load_initial().unwrap();
        assert!(graph == expected);

        let mut reordered = serde_json::to_vec(&expected).unwrap();
        reordered.extend(std::iter::repeat_n(b' ', 20_000));
        fs::write(&path, &reordered).unwrap();
        let (SavedSnapshot { graph, .. }, version) = load_versioned_snapshot(&path).unwrap();
        assert!(graph == expected && store.is_current(&graph));
        assert!(version == SnapshotVersion::read(&path).unwrap());

        let updated = Graph {
            revision: 3,
            ..graph.clone()
        };
        assert!(store.save(&graph, &updated, None).is_ok());
        assert!(store.load().unwrap() == updated);
        assert!(store.version == SnapshotVersion::read(&path).unwrap());
    }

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
        assert!(store.save(&initial, &committed, None).is_ok());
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
            store.save(&committed, &initial, None),
            Err(SaveError::SnapshotChanged)
        ));
        assert_eq!(fs::read_to_string(&path).unwrap(), changed);
    }
}
