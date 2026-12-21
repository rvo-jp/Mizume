//! Project the native CLI contract without exposing the entry's implementation.
use super::project_file_effects;
use crate::{
    effects::EffectIndex,
    model::{Graph, Node, positional_parameters},
};
use serde_json::{Value, json};

pub(super) fn project(graph: &Graph, include_effects: bool, include_paths: bool) -> Value {
    let Some(entry) = graph.entry else {
        return json!({"revision":graph.revision,"entry":null});
    };
    let Node::Function { name, params, .. } = &graph.nodes[&entry] else {
        unreachable!("checked native entry");
    };
    let command = graph.command_line();
    let positionals: Vec<_> = positional_parameters(params, command)
        .map(|parameter| {
            let Node::Parameter { name, ty } = &graph.nodes[&parameter] else {
                unreachable!("checked CLI parameter");
            };
            json!({"parameter":parameter,"name":name,"type":ty})
        })
        .collect();
    let option = command.and_then(|cli| cli.choice).map(|choice| {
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
    let mut result = json!({"revision":graph.revision,"entry":entry,"name":name,
        "positionals":positionals,"option":option});
    if include_effects || include_paths {
        let effects = EffectIndex::of(graph, include_paths);
        project_file_effects(effects, entry, include_paths, &mut result);
    }
    result
}
