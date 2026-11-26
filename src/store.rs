mod snapshot;

pub(crate) use snapshot::read as read_snapshot;

use crate::model::Graph;
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions, TryLockError},
    io::{self, BufReader, BufWriter, Write},
    path::{Path, PathBuf},
};

pub struct Store {
    path: PathBuf,
    _lock: File,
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
        require_regular_file_if_present(&lock_path)?;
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
        Ok(Self { path, _lock: lock })
    }

    pub fn load(&self) -> io::Result<Graph> {
        match load_snapshot(&self.path) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(Graph::default()),
            result => result,
        }
    }

    pub fn save(&self, graph: &Graph) -> io::Result<()> {
        save_snapshot(&self.path, graph)
    }
}

pub(crate) fn save_snapshot(path: &Path, graph: &Graph) -> io::Result<()> {
    let mut temp = tempfile::NamedTempFile::new_in(parent(path))?;
    {
        let mut writer = BufWriter::new(temp.as_file_mut());
        snapshot::write(&mut writer, graph)?;
        writeln!(writer)?;
        writer.flush()?;
    }
    temp.as_file().sync_all()?;
    temp.persist(path)?;
    Ok(())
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
    require_regular_file_if_present(path)?;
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

fn require_regular_file_if_present(path: &Path) -> io::Result<()> {
    match fs::symlink_metadata(path) {
        Ok(metadata) if metadata.is_file() => Ok(()),
        Ok(_) => Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "expected a regular file",
        )),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error),
    }
}
