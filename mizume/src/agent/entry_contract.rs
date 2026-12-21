//! Project the native CLI contract without exposing the entry's implementation.
use super::project_file_effects;
use crate::{
    effects::EffectIndex,
    kernel::{Outcome, failure},
    model::Graph,
};
use serde_json::{Value, json};

pub(super) fn project(
    graph: &Graph,
    include_effects: bool,
    include_paths: bool,
    option_value: Option<&str>,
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
        .map(|label| {
            options
                .as_ref()
                .and_then(|(values, _)| {
                    values
                        .iter()
                        .find_map(|&(name, code)| (name == label).then_some(code))
                })
                .ok_or_else(|| {
                    failure(
                        "unknown_cli_option_value",
                        interface.entry,
                        "choose one of the entry's named option values",
                    )
                })
        })
        .transpose()?;
    let option = choice.zip(options).map(|(choice, (values, default))| {
        let default = default.and_then(|code| {
            values
                .iter()
                .find_map(|&(label, value)| (value == code).then_some(label))
        });
        let labels: Vec<_> = values.iter().map(|&(label, _)| label).collect();
        json!({"parameter":choice.parameter(),"name":choice.option(),
               "values":labels,"default":default})
    });
    let mut result = json!({"revision":graph.revision,"entry":interface.entry,"name":interface.name,
        "positionals":positionals,"option":option});
    if include_effects || include_paths || selection.is_some() {
        let effects = EffectIndex::of(graph, include_paths);
        let selected = selection.and_then(|code| effects.entry_mode(graph, interface, code));
        if let Some(value) = option_value {
            result["effect_scope"] = json!({"option_value":value,
                "scope":if selected.is_some() { "selected_call" } else { "whole_entry" }});
        }
        let scope = selected.unwrap_or_else(|| effects.scope(interface.entry));
        project_file_effects(&scope, include_paths, &mut result);
    }
    Ok(result)
}
