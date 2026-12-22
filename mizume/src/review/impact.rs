//! Short dependency paths to change sites in one snapshot at a time.
use super::{alignment::AlignedBase, output_commit, read_limits};
use crate::model::{Graph, Id, Node};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet, VecDeque, btree_map::Entry};

const PATH_END: usize = 6;

#[derive(Serialize)]
pub(super) struct Route<'a> {
    relation: Relation,
    change: SourceChange,
    steps: Vec<Step<'a>>,
    omitted_steps: usize,
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum Relation {
    Dependency,
    RequirementLink,
    ExecutableEntry,
    ExecutableCommandLine,
    ExecutableReadPolicy,
    ExecutableOutputPolicy,
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum SourceChange {
    Added,
    Removed,
    Revised,
    EntryOrMembershipChanged,
}

#[derive(Serialize)]
struct Step<'a> {
    id: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    base_id: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    name: Option<&'a str>,
}

pub(super) fn route<'a>(
    target: Id,
    baseline: &'a AlignedBase,
    candidate: &'a Graph,
    seeds: &BTreeSet<Id>,
    before: bool,
) -> Option<Route<'a>> {
    let graph = if before { &baseline.graph } else { candidate };
    let node = graph.nodes.get(&target)?;
    let executable_example = matches!(
        node,
        Node::Requirement {
            exit_code: Some(_),
            ..
        }
    );
    let (relation, mut ids) = if let Some(path) = dependency_path(graph, target, seeds) {
        (Relation::Dependency, path)
    } else if executable_example
        && let Some(entry) = graph.entry
        && let Some(mut path) = dependency_path(graph, entry, seeds)
    {
        path.insert(0, target);
        (Relation::ExecutableEntry, path)
    } else if (graph.entry == Some(target) || executable_example)
        && let Some(cli) = graph.command_line()
        && let Some(mut path) = dependency_path(graph, cli.id, seeds)
    {
        path.insert(0, target);
        (Relation::ExecutableCommandLine, path)
    } else if (graph.entry == Some(target) || executable_example)
        && let Some((requirement, publication)) = graph.entry_publication()
        && let Some(verification) = publication.verify_candidate
        && let Some(mut path) = dependency_path(graph, verification.function, seeds)
    {
        path.insert(0, target);
        path.insert(1, requirement);
        (Relation::ExecutableOutputPolicy, path)
    } else if (graph.entry == Some(target) || executable_example)
        && let Some((source, relation)) = seeds.iter().find_map(|id| {
            let here = graph.nodes.get(id);
            let old = baseline.graph.nodes.get(id);
            let new = candidate.nodes.get(id);
            if read_limits(here).is_some() && read_limits(old) != read_limits(new) {
                Some((*id, Relation::ExecutableReadPolicy))
            } else if output_commit(graph, here).is_some()
                && output_commit(&baseline.graph, old) != output_commit(candidate, new)
            {
                Some((*id, Relation::ExecutableOutputPolicy))
            } else {
                None
            }
        })
    {
        (relation, vec![target, source])
    } else {
        let function = match *node {
            Node::Function { .. } => target,
            Node::CExport { function, .. } => function,
            _ => return None,
        };
        let (source, scope) = seeds.iter().find_map(|id| {
            let node = graph.nodes.get(id)?;
            if !node.requirement_targets(graph)?.contains(&function) {
                return None;
            }
            match node {
                Node::Requirement { targets, .. } if !targets.contains(&function) => {
                    Some((*id, targets.first().copied()))
                }
                _ => Some((*id, None)),
            }
        })?;
        let mut path = vec![target];
        path.extend(scope);
        path.push(source);
        (Relation::RequirementLink, path)
    };
    let source = *ids.last().expect("a route has a change site");
    let change = match (
        baseline.graph.nodes.get(&source),
        candidate.nodes.get(&source),
    ) {
        (None, _) => SourceChange::Added,
        (_, None) => SourceChange::Removed,
        (Some(old), Some(current)) if old != current => SourceChange::Revised,
        _ => SourceChange::EntryOrMembershipChanged,
    };
    let omitted_steps = ids.len().saturating_sub(2 * PATH_END);
    ids.drain(PATH_END.min(ids.len())..PATH_END.min(ids.len()) + omitted_steps);
    let steps = ids
        .into_iter()
        .map(|id| {
            let name = match &graph.nodes[&id] {
                Node::Module { name, .. }
                | Node::NativeArchive { name, .. }
                | Node::Function { name, .. }
                | Node::RecordType { name, .. }
                | Node::RecordField { name, .. } => Some(name.as_str()),
                Node::CExport { symbol, .. } | Node::CImport { symbol, .. } => {
                    Some(symbol.as_str())
                }
                Node::CResource { c_tag, .. } => Some(c_tag.as_str()),
                _ => None,
            };
            let base_id = baseline.source_id(id);
            Step {
                id,
                base_id: (before && base_id != id).then_some(base_id),
                name,
            }
        })
        .collect();
    Some(Route {
        relation,
        change,
        steps,
        omitted_steps,
    })
}

fn dependency_path(graph: &Graph, target: Id, seeds: &BTreeSet<Id>) -> Option<Vec<Id>> {
    let mut previous = BTreeMap::from([(target, target)]);
    let mut pending = VecDeque::from([target]);
    while let Some(id) = pending.pop_front() {
        if seeds.contains(&id) {
            let mut reverse = vec![id];
            let mut step = id;
            while step != target {
                step = previous[&step];
                reverse.push(step);
            }
            reverse.reverse();
            return Some(reverse);
        }
        graph.nodes[&id].dependencies(|dependency| {
            if let Entry::Vacant(entry) = previous.entry(dependency) {
                entry.insert(id);
                pending.push_back(dependency);
            }
        });
    }
    None
}
