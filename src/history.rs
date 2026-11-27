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
    path::{Component, Path},
    process::{Command, Stdio},
    vec::IntoIter,
};

pub(crate) const COMMIT_ID_PATTERN: &str = "^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$";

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
    let directory = path.parent().expect("store path is absolute");
    let commit = resolve_commit(directory, reference)?;
    let (_, pathspec) = location(path)?;
    let blob = regular_blob(directory, &commit, &pathspec)?;
    Ok((commit, read_review_graph(directory, &blob)?))
}

pub(crate) fn resolve_commit(directory: &Path, reference: &str) -> Outcome<String> {
    if !valid_oid(reference) {
        return Err(failure(
            "invalid_review_base",
            None,
            "use a full Git commit ID",
        ));
    }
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
    Ok(commit)
}

pub(crate) fn evidence_at(
    path: &Path,
    commit: &str,
    name: &str,
    max_bytes: usize,
) -> Outcome<Vec<u8>> {
    tracked_file_at(path, commit, name, max_bytes, "invalid_baseline_evidence")
}

pub(crate) fn reference_snapshot_at(
    path: &Path,
    revision: &str,
    name: &str,
) -> Outcome<(String, Graph)> {
    let invalid = |message| failure("invalid_reference_snapshot", None, message);
    let directory = path.parent().expect("store path is absolute");
    let commit = resolve_commit(directory, revision)
        .map_err(|_| invalid("select an exact approved reference commit"))?;
    let bytes = tracked_file_at(
        path,
        &commit,
        name,
        MAX_BLOB_BYTES,
        "invalid_reference_snapshot",
    )?;
    let graph = read_snapshot(bytes.as_slice())
        .map_err(|_| invalid("could not read the approved reference SPG"))?;
    Ok((commit, graph))
}

fn tracked_file_at(
    path: &Path,
    commit: &str,
    name: &str,
    max_bytes: usize,
    code: &'static str,
) -> Outcome<Vec<u8>> {
    let invalid = |message| failure(code, None, message);
    if !valid_oid(commit) || !valid_snapshot_json_name(name) {
        return Err(invalid(
            "select a JSON file in the exact approved Git snapshot directory",
        ));
    }
    let directory = path.parent().expect("store path is absolute");
    tracked_file(directory, commit, name, max_bytes, code)
}

pub(crate) fn valid_snapshot_json_name(name: &str) -> bool {
    let path = Path::new(name);
    let mut parts = path.components();
    matches!(parts.next(), Some(Component::Normal(part)) if part == path.as_os_str())
        && parts.next().is_none()
        && path.extension() == Some(OsStr::new("json"))
}

pub(crate) fn tracked_file(
    directory: &Path,
    commit: &str,
    name: &str,
    max_bytes: usize,
    code: &'static str,
) -> Outcome<Vec<u8>> {
    let invalid = |message| failure(code, None, message);
    if !valid_oid(commit) {
        return Err(invalid("select a full Git commit ID"));
    }
    // Without --full-tree, Git reports names relative to the project's directory.
    let tree = git(directory, &["ls-tree", "-l", "-z", commit, "--", name])
        .map_err(|_| invalid("could not locate the file in the approved Git snapshot"))?;
    let (blob, size) = regular_tree_entry(&tree, name)
        .ok_or_else(|| invalid("select a tracked regular file at the approved commit"))?;
    let size = size
        .filter(|&size| size <= max_bytes)
        .ok_or_else(|| invalid("invalid tracked file size"))?;
    let bytes = git(directory, &["cat-file", "blob", blob])
        .map_err(|_| invalid("could not read the approved file"))?;
    if bytes.len() != size {
        return Err(invalid("the approved file size changed"));
    }
    Ok(bytes)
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

pub(crate) fn valid_oid(text: &str) -> bool {
    matches!(text.len(), 40 | 64) && text.bytes().all(|b| b.is_ascii_hexdigit())
}

fn regular_blob(directory: &Path, commit: &str, pathspec: &str) -> Outcome<String> {
    let tree = git(
        directory,
        &["ls-tree", "--full-tree", "-z", commit, "--", pathspec],
    )?;
    regular_tree_entry(&tree, pathspec)
        .filter(|(_, size)| size.is_none())
        .map(|(oid, _)| oid.to_owned())
        .ok_or_else(|| {
            failure(
                "history_snapshot_unavailable",
                None,
                "the snapshot must be a regular tracked file at each examined commit",
            )
        })
}

fn regular_tree_entry<'a>(tree: &'a [u8], path: &str) -> Option<(&'a str, Option<usize>)> {
    let (header, name) = std::str::from_utf8(tree.strip_suffix(b"\0")?)
        .ok()?
        .split_once('\t')?;
    let mut fields = header.split_ascii_whitespace();
    let mode = fields.next()?;
    let kind = fields.next()?;
    let oid = fields.next()?;
    let size = match fields.next() {
        Some(field) => Some(field.parse().ok()?),
        None => None,
    };
    (name == path
        && matches!(mode, "100644" | "100755")
        && kind == "blob"
        && valid_oid(oid)
        && fields.next().is_none())
    .then_some((oid, size))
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
