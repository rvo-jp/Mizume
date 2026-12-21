//! Resolve the file roles of one executable publication requirement.
use super::{FileEffect, FileEffectPolicy, FilePermission, Id, MAX_PROTECTED_INPUTS, Node};
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum OutputPublication {
    Destination(Id),
    Checked(OutputPaths),
    FromFileEffects {
        from_file_effects: bool,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        regular_destination: bool,
    },
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct OutputPaths {
    pub destination: Id,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    #[schemars(length(max = MAX_PROTECTED_INPUTS))]
    pub protect_inputs: Vec<Id>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub regular_destination: bool,
}

impl OutputPaths {
    pub(crate) fn has_path_checks(&self) -> bool {
        !self.protect_inputs.is_empty() || self.regular_destination
    }
}

impl OutputPublication {
    pub(crate) fn resolve(
        &self,
        effects: Option<&FileEffectPolicy>,
    ) -> Result<OutputPaths, &'static str> {
        match self {
            Self::Destination(destination) => Ok(OutputPaths {
                destination: *destination,
                protect_inputs: Vec::new(),
                regular_destination: false,
            }),
            Self::Checked(paths) if paths.has_path_checks() => Ok(paths.clone()),
            Self::Checked(_) => Err("protect one or more inputs or require a regular destination"),
            Self::FromFileEffects {
                from_file_effects,
                regular_destination,
            } => {
                let Some(FileEffectPolicy::Always(allowed)) =
                    effects.filter(|_| *from_file_effects)
                else {
                    return Err(
                        "derive the destination and protected inputs from this requirement's unconditional file effects",
                    );
                };
                let mut inputs = Vec::new();
                let mut destination = None;
                for permission in allowed {
                    match *permission {
                        FilePermission::Parameter {
                            effect: FileEffect::Read,
                            parameter,
                        } => {
                            inputs.push(parameter);
                        }
                        FilePermission::Parameter {
                            effect: FileEffect::Write,
                            parameter,
                        } if destination.is_none() => {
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
                    protect_inputs: inputs,
                    regular_destination: *regular_destination,
                })
            }
        }
    }
}

impl Node {
    pub(crate) fn output_paths(&self) -> Option<Result<OutputPaths, &'static str>> {
        let Self::Requirement {
            publish_output_on_success: Some(publication),
            allowed_file_effects,
            ..
        } = self
        else {
            return None;
        };
        Some(publication.resolve(allowed_file_effects.as_ref()))
    }
}
