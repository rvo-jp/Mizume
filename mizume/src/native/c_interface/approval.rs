//! Compare the final release imports to headers selected by the release host.
use super::{Host, confirm_archive_imports};
use crate::{
    digest::is_sha256,
    history,
    kernel::{Outcome, failure},
    model::c_abi,
    model::{ArchivePin, Graph, Id, Node},
};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::OsStr,
    fs,
    path::Path,
};

const MAX_HEADER_BYTES: usize = 8 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Approval {
    archive: Id,
    sha256: String,
    commit: String,
    header: String,
    files: Vec<String>,
    #[serde(default)]
    return_from: Vec<ReturnFrom>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReturnFrom {
    export: String,
    import: String,
}

#[derive(Serialize)]
pub(crate) struct Receipt {
    archive: Id,
    checked_import_symbols: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    checked_export_results: Option<usize>,
}

pub(crate) fn valid(approvals: &[Approval], shared_library: bool) -> bool {
    let mut archives = BTreeSet::new();
    let mut export_owners = BTreeMap::new();
    approvals.len() <= 16
        && approvals.iter().all(|approval| {
            let mut exports = BTreeSet::new();
            approval.archive != Id(0)
                && archives.insert((approval.archive, approval.sha256.as_str()))
                && is_sha256(&approval.sha256)
                && history::valid_oid(&approval.commit)
                && Path::new(&approval.header).extension() == Some(OsStr::new("h"))
                && (1..=64).contains(&approval.files.len())
                && approval.files.contains(&approval.header)
                && (shared_library || approval.return_from.is_empty())
                && approval.return_from.len() <= super::MAX_SYMBOLS
                && approval.return_from.iter().all(|rule| {
                    c_abi::valid_symbol(&rule.export)
                        && c_abi::valid_symbol(&rule.import)
                        && exports.insert(&rule.export)
                        && *export_owners
                            .entry(&rule.export)
                            .or_insert(approval.archive)
                            == approval.archive
                })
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
    let active: Vec<_> = approvals
        .iter()
        .filter(|approval| {
            graph
                .archive_dependency(approval.archive)
                .and_then(|source| source.digest(host))
                == Some(&approval.sha256)
        })
        .collect();
    let active_ids: BTreeSet<_> = active.iter().map(|approval| approval.archive).collect();
    if let Some(&unapproved) = approved.difference(&active_ids).next() {
        return Err(failure(
            "unapproved_native_archive",
            unapproved,
            "the target's pinned archive must match one of the release host's approved digests",
        ));
    }
    confirm_export_results(graph, &active)?;
    active
        .into_iter()
        .map(|approval| approval.check(directory, graph))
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
            checked_export_results: (!self.return_from.is_empty())
                .then_some(self.return_from.len()),
        })
    }
}

fn confirm_export_results(graph: &Graph, approvals: &[&Approval]) -> Outcome<()> {
    if approvals
        .iter()
        .all(|approval| approval.return_from.is_empty())
    {
        return Ok(());
    }
    let exports: BTreeMap<_, _> = c_abi::exports(graph)
        .map(|(id, symbol, function, _)| (symbol, (id, function)))
        .collect();
    let mut origins = BTreeMap::new();
    for approval in approvals {
        for rule in &approval.return_from {
            let (id, function) = exports.get(rule.export.as_str()).copied().ok_or_else(|| {
                failure(
                    "missing_approved_c_export",
                    approval.archive,
                    format!("the release must export {}", rule.export),
                )
            })?;
            if !return_import(graph, function, &mut origins).is_some_and(|import| {
                graph.native_archive_pin(import) == Some(&ArchivePin::Shared { dependency: approval.archive })
                    && matches!(&graph.nodes[&import], Node::CImport { symbol, .. } if symbol == &rule.import)
            }) {
                return Err(failure(
                    "unproven_native_export_result",
                    id,
                    format!("the result of {} must come from {} in approved archive {}",
                            rule.export, rule.import, approval.archive),
                ));
            }
        }
    }
    Ok(())
}

// A return's source is either a direct external call or the return of an
// internal call. The latter is checked independently of the caller's locals.
fn return_import(
    graph: &Graph,
    function: Id,
    origins: &mut BTreeMap<Id, Option<Id>>,
) -> Option<Id> {
    let mut target = function;
    let mut seen = BTreeSet::new();
    while seen.insert(target) {
        match graph.nodes.get(&target)? {
            Node::CImport { .. } => return Some(target),
            Node::Function { body, result, .. } => {
                target = (*origins
                    .entry(target)
                    .or_insert_with(|| return_source(graph, *body, *result)))?;
            }
            _ => return None,
        }
    }
    None
}

fn return_source(graph: &Graph, body: Id, result: Id) -> Option<Id> {
    let Node::Block { statements } = graph.nodes.get(&body)? else {
        return None;
    };
    let mut locals = BTreeMap::new();
    for &statement in statements {
        let (binding, value) = match &graph.nodes[&statement] {
            Node::Let { value, .. } => (statement, *value),
            Node::Set { binding, value } => (*binding, *value),
            _ => {
                forget_possible_writes(graph, statement, &mut locals);
                continue;
            }
        };
        // Evaluate using the values at this assignment, before replacing the
        // destination. A previously saved copy retains its earlier source.
        let origin = value_source(graph, value, &locals);
        forget_possible_writes(graph, value, &mut locals);
        if let Some(origin) = origin {
            locals.insert(binding, origin);
        } else {
            locals.remove(&binding);
        }
    }
    value_source(graph, result, &locals)
}

fn value_source(graph: &Graph, mut value: Id, locals: &BTreeMap<Id, Id>) -> Option<Id> {
    loop {
        match graph.nodes.get(&value)? {
            Node::Call { function, .. } => return Some(*function),
            Node::UnsafeCCall { import, .. } => return Some(*import),
            Node::Read { binding } => return locals.get(binding).copied(),
            Node::RecordGet { value: record, .. } => value = *record,
            _ => return None,
        }
    }
}

fn forget_possible_writes(graph: &Graph, root: Id, locals: &mut BTreeMap<Id, Id>) {
    let mut pending = vec![root];
    while let Some(id) = pending.pop().filter(|_| !locals.is_empty()) {
        let node = &graph.nodes[&id];
        node.visit_possible_local_writes(|binding| {
            locals.remove(&binding);
        });
        node.children(|child, _| pending.push(child));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn return_origin_respects_the_time_of_a_copy_and_conditional_overwrites() {
        let mut graph: Graph = serde_json::from_value(json!({
            "format": 1,
            "revision": 0,
            "next_id": 33,
            "entry": null,
            "nodes": {
                "1": {"kind": "block", "statements": [2, 4, 6]},
                "2": {"kind": "let", "name": "current", "ty": "i32", "value": 3},
                "3": {"kind": "unsafe_c_call", "import": 20, "args": []},
                "4": {"kind": "let", "name": "saved", "ty": "i32", "value": 5},
                "5": {"kind": "read", "binding": 2},
                "6": {"kind": "set", "binding": 2, "value": 7},
                "7": {"kind": "unsafe_c_call", "import": 21, "args": []},
                "8": {"kind": "read", "binding": 4},
                "9": {"kind": "read", "binding": 2},
                "10": {"kind": "if", "condition": 11, "then_block": 12, "else_block": 15},
                "11": {"kind": "bool", "value": true},
                "12": {"kind": "block", "statements": [13]},
                "13": {"kind": "set", "binding": 4, "value": 14},
                "14": {"kind": "unsafe_c_call", "import": 21, "args": []},
                "15": {"kind": "block", "statements": []},
                "16": {"kind": "with_c_resource", "resource": 32, "body": 15,
                       "on_unavailable": 17, "release_result": 4},
                "17": {"kind": "block", "statements": []},
                "18": {"kind": "parameter", "name": "path", "ty": "path"},
                "19": {"kind": "read", "binding": 18},
                "22": {"kind": "with_directory_input", "path": 19, "body": 15,
                       "on_unavailable": 17, "close_status": 4},
                "23": {"kind": "let", "name": "scanned", "ty": "i32", "value": 24},
                "24": {"kind": "fold_file", "path": 25, "initial": 26, "state": 27,
                       "byte": 28, "update": 29, "max_buffer_bytes": 64, "status": 4},
                "25": {"kind": "read", "binding": 18},
                "26": {"kind": "i32", "value": 0},
                "27": {"kind": "parameter", "name": "count", "ty": "i32"},
                "28": {"kind": "parameter", "name": "byte", "ty": "i32"},
                "29": {"kind": "read", "binding": 27},
                "30": {"kind": "parameter", "name": "captured", "ty": "i32"},
                "31": {"kind": "parameter", "name": "line", "ty": "byte_view"},
            },
        }))
        .unwrap();
        assert_eq!(return_source(&graph, Id(1), Id(9)), Some(Id(21)));
        assert_eq!(return_source(&graph, Id(1), Id(8)), Some(Id(20)));
        for statement in [Id(10), Id(16), Id(22), Id(23)] {
            graph.nodes.insert(
                Id(1),
                Node::Block {
                    statements: vec![Id(2), Id(4), Id(6), statement],
                },
            );
            assert_eq!(return_source(&graph, Id(1), Id(8)), None, "{statement}");
            assert_eq!(
                return_source(&graph, Id(1), Id(9)),
                Some(Id(21)),
                "{statement}"
            );
        }

        let Node::FoldFile {
            line, byte, status, ..
        } = graph.nodes.get_mut(&Id(24)).unwrap()
        else {
            panic!("expected the file fold");
        };
        *line = Some(
            serde_json::from_value(json!({"binding":31,"max_bytes":64,
            "captures":[{"binding":30,"from":4}]}))
            .unwrap(),
        );
        *byte = None;
        *status = None;
        assert_eq!(return_source(&graph, Id(1), Id(8)), Some(Id(20)));
        let capture_may_write = |graph: &Graph| {
            graph
                .incoming()
                .to(Id(4))
                .iter()
                .find(|edge| edge.source == Id(24))
                .unwrap()
                .may_write
        };
        assert!(!capture_may_write(&graph));

        let Node::FoldFile { status, .. } = graph.nodes.get_mut(&Id(24)).unwrap() else {
            panic!("expected the file fold");
        };
        *status = Some(Id(4));
        assert_eq!(return_source(&graph, Id(1), Id(8)), None);
        assert!(capture_may_write(&graph));
    }
}
