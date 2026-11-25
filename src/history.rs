//! Read a tracked snapshot at a specific commit or along its first-parent history.
use crate::{
    kernel::{Outcome, failure},
    model::Graph,
    store::read_snapshot,
};
use std::{
    env,
    ffi::OsStr,
    io::BufReader,
    path::Path,
    process::{Command, Stdio},
    vec::IntoIter,
};

const MAX_COMMITS: usize = 33; // HEAD and at most 32 first parents.
const MAX_BLOB_BYTES: usize = 16 * 1024 * 1024;

pub(crate) struct History<'a> {
    directory: &'a Path,
    pathspec: String,
    head: String,
    ancestors: IntoIter<String>,
    last_blob: String,
}

impl<'a> History<'a> {
    pub fn open(path: &'a Path, current: &Graph) -> Outcome<Self> {
        let (directory, pathspec) = location(path)?;
        let head = head(directory)?;
        let depth = format!("--max-count={MAX_COMMITS}");
        let chain = line(directory, &["rev-list", "--first-parent", &depth, &head])?;
        let mut ancestors = chain.lines();
        if ancestors.next() != Some(head.as_str()) || !ancestors.clone().all(valid_oid) {
            return Err(invalid_history(
                "could not read a first-parent commit chain",
            ));
        }
        let blob = regular_blob(directory, &head, &pathspec)?;
        if &read_graph(directory, &blob)? != current {
            return Err(failure(
                "history_head_mismatch",
                None,
                "the current graph must match its tracked snapshot at Git HEAD",
            ));
        }
        Ok(Self {
            directory,
            pathspec,
            head,
            ancestors: ancestors.map(str::to_owned).collect::<Vec<_>>().into_iter(),
            last_blob: blob,
        })
    }

    pub fn anchor(&self) -> &str {
        &self.head
    }

    pub fn next(&mut self) -> Outcome<Option<(String, Graph)>> {
        for commit in self.ancestors.by_ref() {
            let blob = regular_blob(self.directory, &commit, &self.pathspec)?;
            if blob == self.last_blob {
                continue;
            }
            let graph = read_graph(self.directory, &blob)?;
            self.last_blob = blob;
            return Ok(Some((commit, graph)));
        }
        Ok(None)
    }
}

pub(crate) fn snapshot_at(path: &Path, reference: &str) -> Outcome<(String, Graph)> {
    if !valid_oid(reference) {
        return Err(failure(
            "invalid_review_base",
            None,
            "use HEAD or a full Git commit ID",
        ));
    }
    let (directory, pathspec) = location(path)?;
    let spec = format!("{reference}^{{commit}}");
    let commit = line(
        directory,
        &["rev-parse", "--verify", "--end-of-options", &spec],
    )?;
    if !valid_oid(&commit) || !reference.eq_ignore_ascii_case(&commit) {
        return Err(failure(
            "invalid_review_base",
            None,
            "use the exact ID of a commit, without a tag or abbreviated ID",
        ));
    }
    let blob = regular_blob(directory, &commit, &pathspec)?;
    Ok((commit, read_review_graph(directory, &blob)?))
}

fn location(path: &Path) -> Outcome<(&Path, String)> {
    let directory = path.parent().expect("store path is absolute");
    let prefix = line(directory, &["rev-parse", "--show-prefix"])?;
    let name = path
        .file_name()
        .and_then(OsStr::to_str)
        .expect("store snapshot name is UTF-8");
    Ok((directory, format!("{prefix}{name}")))
}

pub(crate) fn head(directory: &Path) -> Outcome<String> {
    let head = line(directory, &["rev-parse", "--verify", "HEAD^{commit}"])?;
    if !valid_oid(&head) {
        return Err(invalid_history("could not identify Git HEAD"));
    }
    Ok(head)
}

fn valid_oid(text: &str) -> bool {
    matches!(text.len(), 40 | 64) && text.bytes().all(|b| b.is_ascii_hexdigit())
}

fn regular_blob(directory: &Path, commit: &str, pathspec: &str) -> Outcome<String> {
    let tree = git(
        directory,
        &["ls-tree", "--full-tree", "-z", commit, "--", pathspec],
    )?;
    let found = tree
        .strip_suffix(b"\0")
        .and_then(|x| std::str::from_utf8(x).ok())
        .and_then(|x| x.split_once('\t'));
    if let Some((header, name)) = found
        && name == pathspec
        && let Some(oid) = header
            .strip_prefix("100644 blob ")
            .or_else(|| header.strip_prefix("100755 blob "))
        && valid_oid(oid)
    {
        return Ok(oid.to_owned());
    }
    Err(failure(
        "history_snapshot_unavailable",
        None,
        "the snapshot must be a regular tracked file at each examined commit",
    ))
}

fn read_graph(directory: &Path, oid: &str) -> Outcome<Graph> {
    let size = line(directory, &["cat-file", "-s", oid])?
        .parse::<usize>()
        .map_err(|_| invalid_history("could not read the snapshot size"))?;
    if size > MAX_BLOB_BYTES {
        return Err(invalid_history(
            "the Git snapshot exceeds the 16 MiB recovery limit",
        ));
    }
    let bytes = git(directory, &["cat-file", "blob", oid])?;
    if bytes.len() != size {
        return Err(invalid_history("the Git snapshot size changed"));
    }
    read_snapshot(bytes.as_slice()).map_err(|error| {
        failure(
            "invalid_repair_history",
            None,
            format!("invalid SPG in Git history: {error}"),
        )
    })
}

fn read_review_graph(directory: &Path, oid: &str) -> Outcome<Graph> {
    // Review reads one explicit baseline. Use the same streaming decoder as
    // the worktree store instead of buffering the whole Git object.
    let mut process = git_command(directory)
        .args(["cat-file", "blob", oid])
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|_| failure("invalid_review_base", None, "could not start Git"))?;
    let stdout = process.stdout.take().expect("Git stdout was piped");
    let graph = read_snapshot(BufReader::new(stdout));
    let status = process.wait().map_err(|_| {
        failure(
            "invalid_review_base",
            None,
            "could not finish reading the Git baseline",
        )
    })?;
    if !status.success() {
        return Err(failure(
            "invalid_review_base",
            None,
            "Git did not deliver the complete baseline",
        ));
    }
    graph.map_err(|error| {
        failure(
            "invalid_review_base",
            None,
            format!("invalid Git baseline SPG: {error}"),
        )
    })
}

fn line(directory: &Path, args: &[&str]) -> Outcome<String> {
    let mut text = String::from_utf8(git(directory, args)?)
        .map_err(|_| invalid_history("invalid Git output"))?;
    if text.pop() != Some('\n') {
        return Err(invalid_history("incomplete Git output"));
    }
    Ok(text)
}

fn git(directory: &Path, args: &[&str]) -> Outcome<Vec<u8>> {
    let output = git_command(directory)
        .args(args)
        .output()
        .map_err(|_| invalid_history("could not start Git to read project history"))?;
    if !output.status.success() {
        return Err(invalid_history(
            "could not read local Git history for the project",
        ));
    }
    Ok(output.stdout)
}

fn git_command(directory: &Path) -> Command {
    let mut command = Command::new("git");
    // Resolve the repository from the locked project's directory. Git may inherit
    // caller overrides that would redirect objects, refs, or the work tree.
    for (name, _) in env::vars_os() {
        if name.as_encoded_bytes().starts_with(b"GIT_") {
            command.env_remove(name);
        }
    }
    command
        .current_dir(directory)
        .env("GIT_NO_LAZY_FETCH", "1")
        .env("GIT_TERMINAL_PROMPT", "0")
        .args(["--no-replace-objects", "--literal-pathspecs"])
        .stdin(Stdio::null())
        .stderr(Stdio::null());
    command
}

fn invalid_history(message: &'static str) -> crate::kernel::Failure {
    failure("invalid_repair_history", None, message)
}
