//! Declare how a native executable binds public arguments to SPG parameters.
use super::{BoundFileReadLimit, FileReadLimit, Graph, Id, Node, PublicationSource, Type};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum CliChoice {
    Boolean {
        parameter: Id,
        option: String,
        when_false: String,
        when_true: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        default: Option<bool>,
    },
    Variants {
        parameter: Id,
        option: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        default_variant: Option<Id>,
    },
}

impl CliChoice {
    pub(crate) fn parameter(&self) -> Id {
        match *self {
            Self::Boolean { parameter, .. } | Self::Variants { parameter, .. } => parameter,
        }
    }

    pub(crate) fn option(&self) -> &str {
        match self {
            Self::Boolean { option, .. } | Self::Variants { option, .. } => option,
        }
    }

    fn has_default(&self) -> bool {
        match self {
            Self::Boolean { default, .. } => default.is_some(),
            Self::Variants {
                default_variant, ..
            } => default_variant.is_some(),
        }
    }

    fn label<'a>(&'a self, graph: &'a Graph, value: &BoundArgumentValue) -> Option<&'a str> {
        match (self, value) {
            (Self::Boolean { when_false, .. }, BoundArgumentValue::Boolean(false)) => {
                Some(when_false)
            }
            (Self::Boolean { when_true, .. }, BoundArgumentValue::Boolean(true)) => Some(when_true),
            (Self::Variants { parameter, .. }, BoundArgumentValue::Variant { variant }) => {
                let (owner, label, _) = graph.choice_variant(*variant)?;
                match graph.nodes.get(parameter) {
                    Some(Node::Parameter {
                        ty: Type::Choice(choice),
                        ..
                    }) if *choice == owner => Some(label),
                    _ => None,
                }
            }
            _ => None,
        }
    }

    pub(crate) fn values<'a>(&'a self, graph: &'a Graph) -> (Vec<CliOption<'a>>, Option<i32>) {
        match self {
            Self::Boolean {
                when_false,
                when_true,
                default,
                ..
            } => (
                vec![
                    CliOption {
                        label: when_false,
                        code: 0,
                        argument: BoundArgumentValue::Boolean(false),
                    },
                    CliOption {
                        label: when_true,
                        code: 1,
                        argument: BoundArgumentValue::Boolean(true),
                    },
                ],
                default.map(i32::from),
            ),
            Self::Variants {
                parameter,
                default_variant,
                ..
            } => {
                let Node::Parameter {
                    ty: Type::Choice(kind),
                    ..
                } = graph.nodes[parameter]
                else {
                    unreachable!("checked CLI choice");
                };
                let values = graph
                    .choice_variants(kind)
                    .expect("checked CLI variants")
                    .iter()
                    .map(|&variant| {
                        let (_, name, code) =
                            graph.choice_variant(variant).expect("checked CLI variant");
                        CliOption {
                            label: name,
                            code,
                            argument: BoundArgumentValue::Variant { variant },
                        }
                    })
                    .collect();
                let default = default_variant.map(|variant| {
                    let (_, _, code) = graph.choice_variant(variant).expect("checked CLI default");
                    code
                });
                (values, default)
            }
        }
    }
}

pub(crate) struct CliOption<'a> {
    pub label: &'a str,
    pub code: i32,
    pub argument: BoundArgumentValue,
}

impl CliOption<'_> {
    pub(crate) fn matches(&self, value: &BoundArgumentValue) -> bool {
        match value {
            BoundArgumentValue::Text(label) => self.label == label,
            value => self.argument == *value,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct CliArgumentParser {
    pub parameter: Id,
    pub function: Id,
    pub success: Id,
}

#[derive(Clone, Copy)]
pub(crate) struct CommandLineRef<'a> {
    pub id: Id,
    pub output: Option<Id>,
    pub choice: Option<&'a CliChoice>,
    pub parsers: &'a [CliArgumentParser],
    pub positionals: Option<&'a [Id]>,
    pub help: &'a str,
}

impl<'a> CommandLineRef<'a> {
    pub(crate) fn parser(self, parameter: Id) -> Option<&'a CliArgumentParser> {
        self.parsers
            .iter()
            .find(|parser| parser.parameter == parameter)
    }
}

#[derive(Clone, Copy)]
pub(crate) struct EntryInterface<'a> {
    graph: &'a Graph,
    pub entry: Id,
    pub name: &'a str,
    pub params: &'a [Id],
    pub command: Option<CommandLineRef<'a>>,
}

impl<'a> EntryInterface<'a> {
    pub(crate) fn bind_read_limit(self, limit: FileReadLimit) -> Option<BoundFileReadLimit> {
        let parameter = match (limit.parameter, limit.role) {
            (None, None) => None,
            (Some(parameter), None) if self.is_path_argument(parameter) => Some(parameter),
            (None, Some(role)) => self
                .graph
                .role_parameter(self.params, role, Type::Path)
                .map(|(_, parameter)| parameter)
                .filter(|&parameter| self.is_path_argument(parameter))
                .map(Some)?,
            _ => return None,
        };
        Some(BoundFileReadLimit {
            parameter,
            max_bytes: limit.max_bytes,
            scope: limit.scope,
        })
    }

    pub(crate) fn output(self) -> Option<Id> {
        self.command.and_then(|cli| cli.output)
    }

    pub(crate) fn publication_source(self, destination: Id) -> Option<PublicationSource> {
        if self.output() == Some(destination) {
            Some(
                self.graph
                    .returned_artifact(self.entry)
                    .map_or(PublicationSource::Streamed, PublicationSource::Returned),
            )
        } else if self.is_path_argument(destination) {
            Some(PublicationSource::Path)
        } else {
            None
        }
    }

    pub(crate) fn publication_source_for(
        self,
        target: Id,
        destination: Id,
    ) -> Option<PublicationSource> {
        if target == self.entry {
            self.publication_source(destination)
        } else {
            None
        }
    }

    pub(crate) fn is_path_argument(self, id: Id) -> bool {
        self.params.contains(&id) && matches!(self.parameter(id), Some((_, Type::Path)))
    }

    /// The producer's parameter order followed by any CLI-only output.
    /// Shell position and option decoding are separate from these operand slots.
    pub(crate) fn decoded_parameters(self) -> impl Iterator<Item = Id> + 'a {
        self.params.iter().copied().chain(self.output())
    }

    pub(crate) fn positionals(self) -> impl Iterator<Item = Id> + 'a {
        let named = self
            .command
            .and_then(|cli| cli.choice)
            .map(CliChoice::parameter);
        let explicit = self.command.and_then(|cli| cli.positionals);
        let extra = self
            .command
            .filter(|_| explicit.is_none())
            .and_then(|cli| cli.output);
        explicit
            .unwrap_or(self.params)
            .iter()
            .copied()
            .chain(extra)
            .filter(move |parameter| Some(*parameter) != named)
    }

    pub(crate) fn positional_index(self, parameter: Id) -> Option<usize> {
        self.positionals().position(|id| id == parameter)
    }

    pub(crate) fn parameter(self, id: Id) -> Option<(&'a str, Type)> {
        match self.graph.nodes.get(&id) {
            Some(Node::Parameter { name, ty, .. }) => Some((name, *ty)),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(transparent)]
pub(crate) struct BoundArguments(pub Vec<BoundArgument>);

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct BoundArgument {
    pub parameter: Id,
    pub value: BoundArgumentValue,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum BoundArgumentValue {
    Text(String),
    Boolean(bool),
    Variant { variant: Id },
}

impl Graph {
    /// The lowest-ID command-line declaration, including invalid drafts.
    pub(crate) fn command_line(&self) -> Option<CommandLineRef<'_>> {
        let (id, node) = self.nodes.command_line_node()?;
        let Node::CommandLine {
            choice,
            parsers,
            output,
            positionals,
            help,
            ..
        } = node
        else {
            unreachable!("the command line index selects a command line node");
        };
        Some(CommandLineRef {
            id,
            output: *output,
            choice: choice.as_ref(),
            parsers,
            positionals: positionals.as_deref(),
            help,
        })
    }

    pub(crate) fn entry_interface(&self) -> Option<EntryInterface<'_>> {
        let entry = self.entry?;
        let Node::Function { name, params, .. } = self.nodes.get(&entry)? else {
            return None;
        };
        Some(EntryInterface {
            graph: self,
            entry,
            name,
            params,
            command: self.command_line(),
        })
    }
}

impl<'a> EntryInterface<'a> {
    pub(crate) fn bound_argv<'b>(
        self,
        arguments: &'b BoundArguments,
    ) -> Result<Vec<&'b str>, &'static str>
    where
        'a: 'b,
    {
        let command = self
            .command
            .ok_or("declare a command line for bound arguments")?;
        let mut bindings = BTreeMap::new();
        for BoundArgument { parameter, value } in &arguments.0 {
            if bindings.insert(*parameter, value).is_some() {
                return Err("each parameter may have only one bound argument");
            }
        }
        let mut argv = Vec::with_capacity(bindings.len() + 2);
        if let Some(choice) = command.choice {
            if let Some(value) = bindings.remove(&choice.parameter()) {
                let label = choice
                    .label(self.graph, value)
                    .ok_or("bind the option to a boolean or a variant of its declared type")?;
                argv.push(choice.option());
                argv.push(label);
            } else if !choice.has_default() {
                return Err("give a value for the required named option");
            }
        }
        argv.push("--");
        for parameter in self.positionals() {
            let Some(BoundArgumentValue::Text(text)) = bindings.remove(&parameter) else {
                return Err("bind each positional parameter to one CLI token");
            };
            if !valid_fixture_argument(text) {
                return Err("keep fixture path arguments in the working directory");
            }
            argv.push(text);
        }
        if !bindings.is_empty() {
            return Err("bind only parameters declared at the executable entry");
        }
        Ok(argv)
    }
}

pub(crate) fn valid_fixture_argument(argument: &str) -> bool {
    !argument.contains(['/', '\\', '\0']) && argument != ".."
}
