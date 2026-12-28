//! Resolve the file roles of one executable publication requirement.
use super::{
    FileEffect, FileEffectPolicy, FilePermission, Graph, Id, MAX_PROTECTED_INPUTS, Node, Type,
};
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum OutputPublication {
    Destination(Id),
    Checked(OutputPaths),
    FromFileEffects {
        from_file_effects: bool,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        regular_destination: bool,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        verify_candidate: Option<OutputVerification>,
    },
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct OutputVerification {
    pub function: Id,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub arguments: Vec<Id>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub success_variant: Option<Id>,
}

#[derive(Clone, Debug)]
pub(crate) struct PublicationSuccess {
    pub sum: Id,
    pub variant: Id,
    pub evidence: Type,
}

#[derive(Clone, Copy, Debug)]
pub(crate) enum ReturnedArtifact {
    Bytes,
    Outcome { sum: Id, success: Id },
}

#[derive(Clone, Copy, Debug)]
pub(crate) enum PublicationSource {
    Path,
    Returned(ReturnedArtifact),
    Streamed,
}

impl OutputVerification {
    pub(crate) fn candidate_type(&self, graph: &Graph, source: PublicationSource) -> Type {
        match source {
            PublicationSource::Returned(_) => Type::ByteView,
            PublicationSource::Path => Type::Path,
            PublicationSource::Streamed => {
                let artifact_view = match graph.nodes.get(&self.function) {
                    Some(Node::Function { params, .. }) => params
                        .first()
                        .and_then(|id| graph.nodes.get(id))
                        .is_some_and(|node| {
                            matches!(
                                node,
                                Node::Parameter {
                                    ty: Type::ArtifactView,
                                    ..
                                }
                            )
                        }),
                    _ => false,
                };
                if artifact_view {
                    Type::ArtifactView
                } else {
                    Type::Path
                }
            }
        }
    }

    pub(crate) fn success(&self, graph: &Graph, entry: Id) -> Option<PublicationSuccess> {
        let variant = self.success_variant?;
        let Node::Function {
            returns: Type::Sum(sum),
            ..
        } = graph.nodes.get(&entry)?
        else {
            return None;
        };
        let evidence = graph.sum_payload(*sum, variant)??;
        Some(PublicationSuccess {
            sum: *sum,
            variant,
            evidence,
        })
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct OutputPaths {
    pub destination: Id,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    #[schemars(length(max = MAX_PROTECTED_INPUTS))]
    pub protect_inputs: Vec<Id>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub protect_completed_input_reads: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub regular_destination: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub stdout_on_dash: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub verify_candidate: Option<OutputVerification>,
}

impl OutputPaths {
    pub(crate) fn has_path_checks(&self) -> bool {
        self.has_unconditional_path_checks() || self.protect_completed_input_reads
    }

    pub(crate) fn has_unconditional_path_checks(&self) -> bool {
        !self.protect_inputs.is_empty() || self.regular_destination
    }
}

impl OutputPublication {
    fn resolve(
        &self,
        graph: &Graph,
        params: &[Id],
        effects: Option<&FileEffectPolicy>,
    ) -> Result<OutputPaths, &'static str> {
        match self {
            Self::Destination(destination) => Ok(OutputPaths {
                destination: *destination,
                protect_inputs: Vec::new(),
                protect_completed_input_reads: false,
                regular_destination: false,
                stdout_on_dash: false,
                verify_candidate: None,
            }),
            Self::Checked(paths)
                if paths.has_path_checks()
                    || paths.verify_candidate.is_some()
                    || paths.stdout_on_dash =>
            {
                Ok(paths.clone())
            }
            Self::Checked(_) => Err("specify an output check or enable stdout delivery"),
            Self::FromFileEffects {
                from_file_effects,
                regular_destination,
                verify_candidate,
            } => {
                let Some(FileEffectPolicy::Always(allowed)) =
                    effects.filter(|_| *from_file_effects)
                else {
                    return Err(
                        "derive the destination and protected inputs from this requirement's unconditional file effects",
                    );
                };
                let mut inputs = BTreeSet::new();
                let mut destination = None;
                for permission in allowed {
                    match permission.for_parameters(graph, params) {
                        Some(FilePermission::Parameter {
                            effect: FileEffect::Read,
                            parameter,
                        }) => {
                            inputs.insert(parameter);
                        }
                        Some(FilePermission::Parameter {
                            effect: FileEffect::Write,
                            parameter,
                        }) if destination.is_none_or(|prior| prior == parameter) => {
                            destination = Some(parameter);
                        }
                        _ => {
                            return Err("declare only specific read paths and a single write path");
                        }
                    }
                }
                let Some(destination) = destination.filter(|_| !inputs.is_empty()) else {
                    return Err("declare input read paths and a single destination write path");
                };
                Ok(OutputPaths {
                    destination,
                    protect_inputs: inputs.into_iter().collect(),
                    protect_completed_input_reads: false,
                    regular_destination: *regular_destination,
                    stdout_on_dash: false,
                    verify_candidate: verify_candidate.clone(),
                })
            }
        }
    }
}

pub(crate) struct DeclaredPublication {
    pub target: Option<Id>,
    pub paths: Result<OutputPaths, &'static str>,
}

fn single_target(targets: &[Id]) -> Option<Id> {
    match targets {
        [target] => Some(*target),
        _ => None,
    }
}

impl Graph {
    /// A draft declaration can have no single target or fail to resolve its paths.
    pub(crate) fn declared_publication(&self, id: Id) -> Option<DeclaredPublication> {
        self.resolve_publication(self.nodes.get(&id)?)
    }

    fn resolve_publication(&self, node: &Node) -> Option<DeclaredPublication> {
        let Node::Requirement {
            publish_output_on_success: Some(publication),
            allowed_file_effects,
            targets,
            ..
        } = node
        else {
            return None;
        };
        let target = single_target(targets);
        let params = match target.and_then(|target| self.nodes.get(&target)) {
            Some(Node::Function { params, .. }) => params.as_slice(),
            _ => &[],
        };
        Some(DeclaredPublication {
            target,
            paths: publication.resolve(self, params, allowed_file_effects.as_ref()),
        })
    }

    /// Resolved single-target declarations, including non-entry targets in drafts.
    pub(crate) fn resolved_publications(&self) -> impl Iterator<Item = (Id, Id, OutputPaths)> + '_ {
        self.nodes.publication_nodes().filter_map(|(id, node)| {
            let declaration = self.resolve_publication(node)?;
            Some((id, declaration.target?, declaration.paths.ok()?))
        })
    }

    pub(crate) fn returned_artifact(&self, function: Id) -> Option<ReturnedArtifact> {
        match self.nodes.get(&function)? {
            Node::Function {
                returns: Type::OwnedBytes,
                ..
            } => Some(ReturnedArtifact::Bytes),
            Node::Function {
                returns: Type::Sum(sum),
                ..
            } => {
                let (success, Type::OwnedBytes) = self.owned_variant(*sum)? else {
                    return None;
                };
                Some(ReturnedArtifact::Outcome { sum: *sum, success })
            }
            _ => None,
        }
    }

    pub(crate) fn entry_publication(&self) -> Option<(Id, OutputPaths)> {
        let entry = self.entry?;
        self.nodes.publication_nodes().find_map(|(id, node)| {
            if matches!(node, Node::Requirement { targets, .. } if single_target(targets) == Some(entry)) {
                self.resolve_publication(node)?
                    .paths
                    .ok()
                    .map(|paths| (id, paths))
            } else {
                None
            }
        })
    }
}
