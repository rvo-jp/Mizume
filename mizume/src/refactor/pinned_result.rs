//! Construct a result whose unique value is given by a retained equation.
use crate::{
    check::{can_call, record_frame_input, validate},
    diagnostic::Diagnostic,
    kernel::{Failure, Outcome, failure, insert_node},
    model::{
        ApprovedPostcondition, BoundEquation, FieldValue, Graph, Id, Node, PredicateObservation,
        RecordFrame, RecordFrameSource, ResultEquation, Type,
    },
    native::equivalence::supports_scalar_comparison,
    refactor::{IdOrName, resolve_module},
};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum Selection {
    /// Construct the missing results governed by one retained condition.
    Requirement { requirement: Id },
    /// Construct every public result Hole from the module and function conditions.
    Module { module: IdOrName },
}

#[derive(Serialize)]
pub(crate) struct Completion {
    #[serde(skip_serializing_if = "Option::is_none")]
    requirement: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    calculation: Option<Id>,
    #[serde(flatten)]
    scope: CompletedScope,
    #[serde(skip_serializing_if = "Option::is_none")]
    field: Option<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    completed_fields: Option<usize>,
}

#[derive(Serialize)]
#[serde(untagged)]
enum CompletedScope {
    Function {
        function: Id,
    },
    Module {
        module: Id,
        completed_functions: usize,
    },
}

pub(crate) fn complete(graph: &mut Graph, selection: Selection) -> Outcome<Completion> {
    validate(graph)?;
    match selection {
        Selection::Requirement { requirement } => complete_requirement(graph, requirement),
        Selection::Module { module } => complete_module(graph, resolve_module(graph, &module)?),
    }
}

fn complete_requirement(graph: &mut Graph, requirement: Id) -> Outcome<Completion> {
    let approval = graph
        .nodes
        .get(&requirement)
        .ok_or_else(|| unsupported(requirement))?;
    let Node::Requirement {
        retained: true,
        targets,
        postcondition: Some(condition),
        ..
    } = approval
    else {
        return Err(unsupported(requirement));
    };
    let &[scope] = targets.as_slice() else {
        return Err(unsupported(requirement));
    };
    let unfinished: Vec<_> = approval
        .requirement_targets(graph)
        .expect("requirement node")
        .iter()
        .copied()
        .filter(|&function| result_hole(graph, function).is_some())
        .collect();
    let Some(&first) = unfinished.first() else {
        return Err(expected_hole(scope));
    };
    let mut trial = graph.clone();
    let (calculation, field, completed_fields) = match condition.as_ref() {
        ApprovedPostcondition::KeepsFields { keeps_fields } => {
            let mut total = BTreeMap::new();
            for &function in &unfinished {
                install_record(graph, &mut trial, function, keeps_fields, &mut total)?;
            }
            (None, None, Some(keeps_fields.except.len()))
        }
        condition => {
            let (_, equation, observes) = approved_equation(graph, condition)
                .filter(|(predicate, ..)| supports_scalar_comparison(graph, *predicate))
                .ok_or_else(|| unsupported(requirement))?;
            let mut field = None;
            for &function in &unfinished {
                field = install(
                    graph,
                    &mut trial,
                    function,
                    &equation,
                    observes,
                    requirement,
                )?;
            }
            (Some(equation.calculation), field, None)
        }
    };
    let scope = if matches!(&graph.nodes[&scope], Node::Module { .. }) {
        CompletedScope::Module {
            module: scope,
            completed_functions: unfinished.len(),
        }
    } else {
        CompletedScope::Function { function: first }
    };
    validate(&trial)?;
    *graph = trial;
    Ok(Completion {
        requirement: Some(requirement),
        calculation,
        scope,
        field,
        completed_fields,
    })
}

pub(crate) struct ModulePlan<'graph> {
    assignments: Vec<(Id, ResultRecipe<'graph>)>,
    pub(crate) blockers: BTreeMap<Id, Failure>,
}

impl ModulePlan<'_> {
    pub(crate) fn derivable(&self) -> usize {
        self.assignments.len()
    }

    pub(crate) fn check_capacity(&self, graph: &Graph) -> Outcome<()> {
        let nodes_needed: usize = self
            .assignments
            .iter()
            .map(|(_, recipe)| recipe.node_count())
            .sum();
        let available = (u32::MAX - graph.next_id) as usize;
        if nodes_needed > available {
            return Err(failure(
                "id_exhausted",
                None,
                "no more node IDs are available",
            ));
        }
        Ok(())
    }
}

enum ResultRecipe<'graph> {
    Call(BoundEquation<'graph>),
    Record {
        from: Id,
        record: Id,
        fields: Vec<(Id, BoundEquation<'graph>)>,
    },
}

impl ResultRecipe<'_> {
    // The result root replaces the existing Hole, so only contained nodes need fresh IDs.
    fn node_count(&self) -> usize {
        match self {
            Self::Call(equation) => equation.input_node_count(),
            Self::Record { fields, .. } => {
                usize::from(!fields.is_empty())
                    + fields
                        .iter()
                        .map(|(_, equation)| 1 + equation.input_node_count())
                        .sum::<usize>()
            }
        }
    }

    fn build(self, trial: &mut Graph) -> Outcome<Node> {
        match self {
            Self::Call(equation) => build_call(trial, &equation),
            Self::Record {
                from,
                record,
                fields,
            } => {
                let base = Node::Read { binding: from };
                if fields.is_empty() {
                    return Ok(base);
                }
                let fields = fields
                    .into_iter()
                    .map(|(field, equation)| {
                        let call = build_call(trial, &equation)?;
                        let value = insert_node(trial, call)?;
                        Ok(FieldValue { field, value })
                    })
                    .collect::<Outcome<_>>()?;
                let base = insert_node(trial, base)?;
                Ok(Node::RecordUpdate {
                    record,
                    base,
                    fields,
                })
            }
        }
    }
}

pub(crate) fn plan_module(graph: &Graph, module: Id) -> ModulePlan<'_> {
    let Node::Module { exports, .. } = &graph.nodes[&module] else {
        unreachable!("the module selector resolved before construction");
    };
    let mut plan = ModulePlan {
        assignments: Vec::new(),
        blockers: BTreeMap::new(),
    };
    let mut total = BTreeMap::new();
    for &function in exports {
        let Some((hole, returns)) = result_hole(graph, function) else {
            continue;
        };
        let recipe = if matches!(returns, Type::Record(_)) {
            combined_frame(graph, module, function)
                .and_then(|frame| record_recipe(graph, function, &frame, &mut total))
        } else {
            scalar_recipe(graph, function, &mut total)
        };
        match recipe {
            Ok(recipe) => plan.assignments.push((hole, recipe)),
            Err(diagnostics) => {
                plan.blockers.insert(function, diagnostics);
            }
        }
    }
    plan
}

fn complete_module(graph: &mut Graph, module: Id) -> Outcome<Completion> {
    let plan = plan_module(graph, module);
    if !plan.blockers.is_empty() {
        return Err(plan.blockers.into_values().flatten().collect());
    }
    let completed_functions = plan.derivable();
    if completed_functions == 0 {
        return Err(expected_hole(module));
    }
    plan.check_capacity(graph)?;
    let mut trial = graph.clone();
    for (hole, recipe) in plan.assignments {
        let result = recipe.build(&mut trial)?;
        trial.nodes.insert(hole, result);
    }
    validate(&trial)?;
    *graph = trial;
    Ok(Completion {
        requirement: None,
        calculation: None,
        scope: CompletedScope::Module {
            module,
            completed_functions,
        },
        field: None,
        completed_fields: None,
    })
}

fn result_hole(graph: &Graph, function: Id) -> Option<(Id, Type)> {
    let Node::Function {
        result, returns, ..
    } = graph.nodes.get(&function)?
    else {
        return None;
    };
    matches!(graph.nodes.get(result), Some(Node::Hole { .. })).then_some((*result, *returns))
}

fn scalar_recipe<'graph>(
    graph: &'graph Graph,
    function: Id,
    total: &mut BTreeMap<Id, bool>,
) -> Outcome<ResultRecipe<'graph>> {
    callable_equations(graph, function)
        .find(|(predicate, equation)| {
            equation.field.is_none() && is_total(graph, total, *predicate)
        })
        .map(|(_, equation)| ResultRecipe::Call(equation))
        .ok_or_else(|| unsupported(function))
}

fn combined_frame(graph: &Graph, module: Id, function: Id) -> Outcome<RecordFrame> {
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("the target has a result Hole");
    };
    let mut frames = scoped_conditions(graph, function, Some(module)).filter_map(|condition| {
        let ApprovedPostcondition::KeepsFields { keeps_fields } = condition else {
            return None;
        };
        let (slot, _) = record_frame_input(graph, function, keeps_fields)?;
        Some((params[slot], &keeps_fields.except))
    });
    let Some((base, fields)) = frames.next() else {
        return Err(failure(
            "pinned_result_frame_needed",
            function,
            "retain an input record as the source of the unchanged result fields",
        ));
    };
    let mut except = fields.clone();
    for (other_base, fields) in frames {
        if base != other_base {
            return Err(failure(
                "pinned_result_frame_needed",
                function,
                "the retained record frames select different input records",
            ));
        }
        // A result may change a field only if every applicable frame allows it.
        except.retain(|field| fields.binary_search(field).is_ok());
    }
    Ok(RecordFrame {
        from: RecordFrameSource::Parameter(base),
        except,
    })
}

fn approved_equation<'a>(
    graph: &'a Graph,
    condition: &'a ApprovedPostcondition,
) -> Option<(Id, ResultEquation<'a>, &'a [PredicateObservation])> {
    let ApprovedPostcondition::Pinned {
        pinned_predicate,
        observes,
    } = condition
    else {
        return None;
    };
    let predicate = pinned_predicate.function;
    Some((predicate, ResultEquation::read(graph, predicate)?, observes))
}

fn install_record(
    graph: &Graph,
    trial: &mut Graph,
    function: Id,
    frame: &RecordFrame,
    total: &mut BTreeMap<Id, bool>,
) -> Outcome<()> {
    let (hole, _) = result_hole(graph, function).expect("the selected result is a Hole");
    let node = record_recipe(graph, function, frame, total)?.build(trial)?;
    trial.nodes.insert(hole, node);
    Ok(())
}

fn record_recipe<'graph>(
    graph: &'graph Graph,
    function: Id,
    frame: &RecordFrame,
    total: &mut BTreeMap<Id, bool>,
) -> Outcome<ResultRecipe<'graph>> {
    let Node::Function { ref params, .. } = graph.nodes[&function] else {
        unreachable!("a checked frame selects a public function");
    };
    let (slot, record) =
        record_frame_input(graph, function, frame).expect("validated record frame");
    let equations = if frame.except.is_empty() {
        BTreeMap::new()
    } else {
        field_equations(graph, function, &frame.except, total)
    };
    if equations.len() != frame.except.len() {
        return Err(frame
            .except
            .iter()
            .filter(|field| !equations.contains_key(field))
            .map(|&field| {
                Diagnostic::new(
                    "pinned_result_field_unresolved",
                    field,
                    "retain a pinned equation with a callable calculation for this result field",
                )
            })
            .collect());
    }
    Ok(ResultRecipe::Record {
        from: params[slot],
        record,
        fields: equations.into_iter().collect(),
    })
}

fn field_equations<'a>(
    graph: &'a Graph,
    function: Id,
    fields: &[Id],
    total: &mut BTreeMap<Id, bool>,
) -> BTreeMap<Id, BoundEquation<'a>> {
    let mut equations = BTreeMap::new();
    for (predicate, bound) in callable_equations(graph, function) {
        if let Some(field) = bound.field
            && fields.binary_search(&field).is_ok()
            && let std::collections::btree_map::Entry::Vacant(slot) = equations.entry(field)
            && is_total(graph, total, predicate)
        {
            // Iteration gives function conditions priority over module conditions.
            // Commit checks the full scope, including any other equations.
            slot.insert(bound);
            if equations.len() == fields.len() {
                break;
            }
        }
    }
    equations
}

fn callable_equations(
    graph: &Graph,
    function: Id,
) -> impl Iterator<Item = (Id, BoundEquation<'_>)> {
    let memberships = graph.function_memberships();
    let owner = memberships.get(&function).map(|owner| owner.module);
    scoped_conditions(graph, function, owner).filter_map(move |condition| {
        let (predicate, equation, observes) = approved_equation(graph, condition)?;
        if !can_call(&memberships, owner, equation.calculation) {
            return None;
        }
        Some((predicate, equation.bind(graph, function, observes)?))
    })
}

fn is_total(graph: &Graph, cache: &mut BTreeMap<Id, bool>, predicate: Id) -> bool {
    *cache
        .entry(predicate)
        .or_insert_with(|| supports_scalar_comparison(graph, predicate))
}

fn scoped_conditions(
    graph: &Graph,
    function: Id,
    owner: Option<Id>,
) -> impl Iterator<Item = &ApprovedPostcondition> {
    std::iter::once(function)
        .chain(owner)
        .flat_map(move |scope| {
            graph.incoming().to(scope).iter().filter_map(move |edge| {
                let Node::Requirement {
                    targets,
                    retained: true,
                    postcondition: Some(condition),
                    ..
                } = &graph.nodes[&edge.source]
                else {
                    return None;
                };
                (targets.as_slice() == [scope]).then_some(condition.as_ref())
            })
        })
}

fn expected_hole(scope: Id) -> crate::kernel::Failure {
    failure(
        "pinned_result_target_not_empty",
        scope,
        "select a scope with a public function containing a result Hole",
    )
}

fn unsupported(requirement: Id) -> crate::kernel::Failure {
    failure(
        "pinned_result_not_determined",
        requirement,
        "select a record frame or a pinned equality to a pure calculation called with observed inputs",
    )
}

fn install(
    graph: &Graph,
    trial: &mut Graph,
    function: Id,
    equation: &ResultEquation<'_>,
    observes: &[PredicateObservation],
    requirement: Id,
) -> Outcome<Option<Id>> {
    let Node::Function {
        result: hole,
        returns,
        ..
    } = &graph.nodes[&function]
    else {
        unreachable!("a checked obligation selects public functions");
    };
    let equation = equation
        .bind(graph, function, observes)
        .ok_or_else(|| unsupported(requirement))?;
    let call = build_call(trial, &equation)?;
    let result = if let Some(field) = equation.field {
        let record = returns.record_id().expect("checked record projection");
        let from = frame_input(graph, function, field)?;
        let base = insert_node(trial, Node::Read { binding: from })?;
        let value = insert_node(trial, call)?;
        Node::RecordUpdate {
            record,
            base,
            fields: vec![FieldValue { field, value }],
        }
    } else {
        call
    };
    trial.nodes.insert(*hole, result);
    Ok(equation.field)
}

fn build_call(trial: &mut Graph, equation: &BoundEquation<'_>) -> Outcome<Node> {
    equation.build_call(|input| {
        let read = insert_node(
            trial,
            Node::Read {
                binding: input.parameter,
            },
        )?;
        match input.field {
            Some(field) => insert_node(trial, Node::RecordGet { value: read, field }),
            None => Ok(read),
        }
    })
}

fn frame_input(graph: &Graph, function: Id, field: Id) -> Outcome<Id> {
    let owner = graph
        .function_memberships()
        .get(&function)
        .map(|owner| owner.module);
    let Node::Function { params, .. } = &graph.nodes[&function] else {
        unreachable!("the checked target is a function");
    };
    let mut bases = scoped_conditions(graph, function, owner).filter_map(|condition| {
        let ApprovedPostcondition::KeepsFields { keeps_fields } = condition else {
            return None;
        };
        if keeps_fields.except.as_slice() != [field] {
            return None;
        }
        let (slot, _) = record_frame_input(graph, function, keeps_fields)?;
        Some(params[slot])
    });
    if let Some(first) = bases.next()
        && bases.all(|base| base == first)
    {
        return Ok(first);
    }
    Err(failure(
        "pinned_result_frame_needed",
        function,
        "retain one unambiguous input record as the source for all other result fields",
    ))
}
