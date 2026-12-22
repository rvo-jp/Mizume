//! Project the native CLI contract without exposing the entry's implementation.
use super::project_file_effects;
use crate::{
    effects::EffectIndex,
    kernel::{Outcome, failure},
    model::{BoundArgumentValue, Graph},
};
use serde_json::{Value, json};

pub(super) fn project(
    graph: &Graph,
    include_effects: bool,
    include_paths: bool,
    option_value: Option<&BoundArgumentValue>,
) -> Outcome<Value> {
    let Some(interface) = graph.entry_interface() else {
        if option_value.is_some() {
            return Err(failure(
                "invalid_arguments",
                None,
                "select an executable entry before looking up an option value",
            ));
        }
        return Ok(json!({"revision":graph.revision,"entry":null}));
    };
    let positionals: Vec<_> = interface
        .positionals()
        .map(|parameter| {
            let (name, ty) = interface
                .parameter(parameter)
                .expect("checked CLI parameter");
            json!({"parameter":parameter,"name":name,"type":ty})
        })
        .collect();
    let choice = interface.command.and_then(|cli| cli.choice);
    let options = choice.map(|choice| choice.values(graph));
    let selection = option_value
        .map(|value| {
            options
                .as_ref()
                .and_then(|(values, _)| values.iter().find(|option| option.matches(value)))
                .ok_or_else(|| {
                    failure(
                        "unknown_cli_option_value",
                        interface.entry,
                        "choose one of the entry's named option values",
                    )
                })
        })
        .transpose()?;
    let option = choice
        .zip(options.as_ref())
        .map(|(choice, (values, default))| {
            let default = default.and_then(|code| {
                values
                    .iter()
                    .find_map(|option| (option.code == code).then_some(option.label))
            });
            let labels: Vec<_> = values.iter().map(|option| option.label).collect();
            json!({"parameter":choice.parameter(),"name":choice.option(),
               "values":labels,"default":default})
        });
    let mut result = json!({"revision":graph.revision,"entry":interface.entry,"name":interface.name,
        "positionals":positionals,"option":option});
    if let Some(parameter) = interface.output() {
        let field = if graph.returned_artifact(interface.entry).is_some() {
            "returned_output"
        } else {
            "streamed_output"
        };
        result[field] = json!(parameter);
    }
    if let Some((_, output)) = graph.entry_publication() {
        if output.stdout_on_dash {
            result["output_stdout_on_dash"] = json!(true);
        }
        if let Some(verification) = output.verify_candidate {
            result["publication_verification"] = json!({"destination":output.destination,
            "function":verification.function,"arguments":verification.arguments});
            if let Some(source) = interface.publication_source(output.destination)
                && verification.candidate_type(graph, source) == crate::model::Type::ArtifactView
            {
                result["publication_verification"]["candidate_type"] = json!("artifact_view");
            }
            if let Some(variant) = verification.success_variant {
                result["publication_verification"]["success_variant"] = json!(variant);
            }
        }
    }
    if include_effects || include_paths || selection.is_some() {
        let effects = EffectIndex::of(graph, include_paths);
        let selected =
            selection.and_then(|option| effects.entry_mode(graph, interface, option.code));
        if let Some(option) = selection {
            result["effect_scope"] = json!({"option_value":option.label,"argument":option.argument,
                "scope":if selected.is_some() { "selected_call" } else { "whole_entry" }});
        }
        let scope = selected.unwrap_or_else(|| effects.executable_scope(interface.entry));
        project_file_effects(&scope, include_paths, &mut result);
    }
    Ok(result)
}
