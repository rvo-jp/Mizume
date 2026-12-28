//! The accepted overview payload and the enabled query forms.
use super::super::{MAX_NAMES, PAGE_CURSOR_DESCRIPTION, api_cases, api_usage, request_cursor};
use crate::{
    kernel::{Outcome, failure},
    model::{BoundArgumentValue, FileEffect, Id},
    refactor::IdOrName,
};
use serde::Deserialize;

#[derive(Deserialize, PartialEq, Eq, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
enum OverviewView {
    EntryContract,
    PublicApi,
    PublicCApi,
    ModulePin,
    PredicatePin,
    ResultCompletion,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub(in crate::agent) struct Overview {
    #[serde(default)]
    pub(super) refresh: bool,
    #[serde(default)]
    #[schemars(
        description = "Return the committed snapshot fingerprint for apply or deliver across sessions."
    )]
    pub(super) include_snapshot_sha256: bool,
    view: Option<OverviewView>,
    #[schemars(description = api_cases::EXAMPLE_QUERY_DESCRIPTION)]
    case: Option<api_cases::ExampleQuery>,
    for_call: Option<api_usage::CallContext>,
    #[serde(default)]
    case_decision: bool,
    #[serde(default)]
    include_node_guide: bool,
    #[serde(default)]
    include_nodes: bool,
    #[serde(default)]
    include_file_effects: bool,
    #[serde(default)]
    include_file_paths: bool,
    #[schemars(description = "Select a named CLI option value for entry_contract file effects.")]
    option_value: Option<BoundArgumentValue>,
    file_effect: Option<FileEffect>,
    #[serde(default, deserialize_with = "request_cursor")]
    #[schemars(with = "Id", description = PAGE_CURSOR_DESCRIPTION)]
    after: Option<Id>,
    module: Option<IdOrName>,
    #[schemars(description = "Select a public Boolean function for predicate_pin.")]
    function: Option<Id>,
    #[serde(default)]
    #[schemars(length(max = MAX_NAMES))]
    names: Vec<String>,
}

pub(super) enum Query {
    EntryContract {
        effects: bool,
        paths: bool,
        option: Option<BoundArgumentValue>,
    },
    ModulePin(IdOrName),
    PredicatePin(Id),
    ResultCompletion {
        module: IdOrName,
        after: Option<Id>,
    },
    Declarations(DeclarationQuery),
}

pub(super) struct DeclarationQuery {
    pub(super) view: DeclarationView,
    pub(super) names: Vec<String>,
    pub(super) module: Option<IdOrName>,
}

#[derive(Clone, Copy, Default)]
pub(super) struct FileDetails {
    pub(super) filter: Option<FileEffect>,
    pub(super) effects: bool,
    pub(super) paths: bool,
}

pub(super) enum DeclarationView {
    Page {
        view: PageView,
        after: Option<Id>,
        files: FileDetails,
    },
    SavedCase {
        c_api: bool,
        case: api_cases::ExampleQuery,
        files: FileDetails,
    },
    Call(api_usage::CallContext),
}

pub(super) enum PageView {
    Roots {
        include_nodes: bool,
        include_node_guide: bool,
    },
    Public {
        c_api: bool,
        case: Option<api_cases::ExampleQuery>,
    },
}

impl DeclarationView {
    pub(super) fn scope(&self) -> (bool, bool, Option<Id>, FileDetails) {
        match *self {
            Self::Page {
                ref view,
                after,
                files,
            } => match view {
                PageView::Roots { .. } => (false, false, after, files),
                PageView::Public { c_api, .. } => (true, *c_api, after, files),
            },
            Self::SavedCase { c_api, files, .. } => (true, c_api, None, files),
            Self::Call(_) => (true, false, None, FileDetails::default()),
        }
    }
}

impl Overview {
    pub(super) fn query(self) -> Outcome<Query> {
        let args = self;
        if args.option_value.is_some() && args.view != Some(OverviewView::EntryContract) {
            return Err(failure(
                "invalid_arguments",
                None,
                "option_value applies to entry_contract",
            ));
        }
        let has_detail_filters = !args.names.is_empty()
            || args.case.is_some()
            || args.case_decision
            || args.for_call.is_some()
            || args.include_nodes
            || args.include_node_guide
            || args.file_effect.is_some();
        if args.view == Some(OverviewView::ResultCompletion) {
            if has_detail_filters
                || args.function.is_some()
                || args.include_file_effects
                || args.include_file_paths
            {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "result_completion accepts a module and an optional blocker cursor",
                ));
            }
            let selector = args.module.ok_or_else(|| {
                failure(
                    "invalid_arguments",
                    None,
                    "result_completion needs a module name or ID",
                )
            })?;
            return Ok(Query::ResultCompletion {
                module: selector,
                after: args.after,
            });
        }
        let has_filters = args.module.is_some() || args.after.is_some() || has_detail_filters;
        if args.view == Some(OverviewView::PredicatePin) {
            if has_filters || args.include_file_effects || args.include_file_paths {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "predicate_pin accepts a single function ID",
                ));
            }
            let function = args.function.ok_or_else(|| {
                failure(
                    "invalid_arguments",
                    None,
                    "predicate_pin needs a public Boolean function ID",
                )
            })?;
            return Ok(Query::PredicatePin(function));
        }
        if args.function.is_some() {
            return Err(failure(
                "invalid_arguments",
                None,
                "function applies to predicate_pin",
            ));
        }
        if args.view == Some(OverviewView::EntryContract) {
            if has_filters {
                return Err(failure(
                    "invalid_arguments",
                    None,
                    "entry_contract selects the executable entry and does not accept a filter or node projection",
                ));
            }
            return Ok(Query::EntryContract {
                effects: args.include_file_effects,
                paths: args.include_file_paths,
                option: args.option_value,
            });
        }
        if args.view == Some(OverviewView::ModulePin) {
            let selector = args.module.ok_or_else(|| {
                failure(
                    "invalid_arguments",
                    None,
                    "module_pin needs a module name or ID",
                )
            })?;
            return Ok(Query::ModulePin(selector));
        }
        if args.names.len() > MAX_NAMES {
            return Err(failure(
                "too_many_names",
                None,
                format!("request at most {MAX_NAMES} names"),
            ));
        }
        if args.for_call.is_some()
            && (args.view != Some(OverviewView::PublicApi)
                || args.case.is_some()
                || args.case_decision
                || args.after.is_some()
                || args.include_file_effects
                || args.include_file_paths
                || args.file_effect.is_some())
        {
            return Err(failure(
                "invalid_arguments",
                None,
                "for_call requires public_api and evaluates the entire selector by signature and file policy",
            ));
        }
        let public_api = args.view.is_some();
        if args.case.is_some() && !public_api {
            return Err(failure(
                "invalid_arguments",
                None,
                "case requires a public API view",
            ));
        }
        if args.case_decision && (args.case.is_none() || args.after.is_some()) {
            return Err(failure(
                "invalid_arguments",
                None,
                "case_decision requires a case and evaluates the entire selector without a cursor",
            ));
        }
        if public_api
            && ((args.names.is_empty() && args.module.is_none() && args.file_effect.is_none())
                || args.include_nodes
                || args.include_node_guide)
        {
            return Err(failure(
                "invalid_arguments",
                None,
                "API views need names, a module, or a file effect filter and exclude bodies and node guides",
            ));
        }
        let files = FileDetails {
            filter: args.file_effect,
            effects: args.include_file_effects,
            paths: args.include_file_paths,
        };
        let c_api = args.view == Some(OverviewView::PublicCApi);
        let view = if let Some(call) = args.for_call {
            DeclarationView::Call(call)
        } else if args.case_decision {
            DeclarationView::SavedCase {
                c_api,
                case: args.case.expect("case was validated"),
                files,
            }
        } else {
            let view = if public_api {
                PageView::Public {
                    c_api,
                    case: args.case,
                }
            } else {
                PageView::Roots {
                    include_nodes: args.include_nodes,
                    include_node_guide: args.include_node_guide,
                }
            };
            DeclarationView::Page {
                view,
                after: args.after,
                files,
            }
        };
        Ok(Query::Declarations(DeclarationQuery {
            view,
            names: args.names,
            module: args.module,
        }))
    }
}
