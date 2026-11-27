//! Compare the final release imports to headers selected by the release host.
use super::{Host, confirm_archive_imports};
use crate::{
    history,
    kernel::{Outcome, failure},
    model::{ArchivePin, Graph, Id, Node},
};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeSet, ffi::OsStr, fs, path::Path};

const MAX_HEADER_BYTES: usize = 8 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Approval {
    archive: Id,
    sha256: String,
    commit: String,
    header: String,
    files: Vec<String>,
}

#[derive(Serialize)]
pub(crate) struct Receipt {
    archive: Id,
    checked_import_symbols: usize,
}

pub(crate) fn valid(approvals: &[Approval]) -> bool {
    let mut archives = BTreeSet::new();
    approvals.len() <= 16
        && approvals.iter().all(|approval| {
            approval.archive != Id(0)
                && archives.insert(approval.archive)
                && approval.sha256.len() == 64
                && approval
                    .sha256
                    .bytes()
                    .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
                && history::valid_oid(&approval.commit)
                && Path::new(&approval.header).extension() == Some(OsStr::new("h"))
                && (1..=64).contains(&approval.files.len())
                && approval.files.contains(&approval.header)
                && {
                    let mut files = BTreeSet::new();
                    approval.files.iter().all(|file| {
                        !file.contains('\0')
                            && file.split('/').all(|part| !matches!(part, "" | "." | ".."))
                            && files.insert(file)
                    })
                }
        })
}

pub(crate) fn confirm(
    directory: &Path,
    graph: &Graph,
    approvals: &[Approval],
) -> Outcome<Vec<Receipt>> {
    if approvals.is_empty() {
        return Ok(Vec::new());
    }
    let host = Host::required()?;
    let approved: BTreeSet<_> = approvals.iter().map(|approval| approval.archive).collect();
    for (&id, node) in &graph.nodes {
        if matches!(node, Node::CImport { .. } | Node::CResource { .. })
            && !matches!(graph.native_archive_pin(id), Some(ArchivePin::Shared { dependency }) if approved.contains(dependency))
        {
            return Err(failure(
                "unapproved_native_import",
                id,
                "bind every release import and resource to an archive with an approved header",
            ));
        }
    }
    approvals
        .iter()
        .map(|approval| {
            if graph
                .archive_dependency(approval.archive)
                .and_then(|source| source.digest(host))
                != Some(&approval.sha256)
            {
                return Err(failure(
                    "unapproved_native_archive",
                    approval.archive,
                    "the target's pinned archive must match the release host's approved digest",
                ));
            }
            approval.check(directory, graph)
        })
        .collect()
}

impl Approval {
    fn check(&self, directory: &Path, graph: &Graph) -> Outcome<Receipt> {
        let invalid = |message| failure("invalid_native_header_approval", self.archive, message);
        let commit = history::resolve_commit(directory, &self.commit)
            .map_err(|_| invalid("select an exact approved header commit"))?;
        let staging_error = |error: std::io::Error| {
            failure(
                "native_header_staging_failed",
                self.archive,
                error.to_string(),
            )
        };
        let temporary = tempfile::tempdir().map_err(staging_error)?;
        let root = temporary.path().canonicalize().map_err(staging_error)?;
        let mut remaining = MAX_HEADER_BYTES;
        for file in &self.files {
            let contents = history::tracked_file(
                directory,
                &commit,
                file,
                remaining,
                "invalid_native_header_approval",
            )?;
            remaining -= contents.len();
            let path = root.join(file);
            fs::create_dir_all(path.parent().expect("an approved file has a parent"))
                .map_err(staging_error)?;
            fs::write(path, contents).map_err(staging_error)?;
        }
        let checked_import_symbols =
            confirm_archive_imports(&root, &self.header, graph, self.archive, true)?;
        Ok(Receipt {
            archive: self.archive,
            checked_import_symbols,
        })
    }
}
