//! Project the native CLI contract without exposing the entry's implementation.
use super::project_file_effects;
use crate::{effects::EffectIndex, model::Graph};
use serde_json::{Value, json};

pub(super) fn project(graph: &Graph, include_effects: bool, include_paths: bool) -> Value {
    let Some(interface) = graph.entry_interface() else {
        return json!({"revision":graph.revision,"entry":null});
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
    let option = interface.command.and_then(|cli| cli.choice).map(|choice| {
        let (values, default) = choice.values(graph);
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
    if include_effects || include_paths {
        let effects = EffectIndex::of(graph, include_paths);
        project_file_effects(effects, interface.entry, include_paths, &mut result);
    }
    result
}
