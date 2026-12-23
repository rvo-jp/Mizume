//! Check the final graph against the old graph and the requested public migration.
//! The verifier consumes neither the edit log nor the rewriter's reported count.
use super::{PublicMigration, public_targets, unique_named};
use crate::{
    kernel::{Failure, Outcome, failure},
    model::{Delegation, Graph, Id, Literal, Node},
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Serialize)]
pub(crate) struct MigrationReceipt {
    base_revision: u32,
    legacy: Id,
    variant: Id,
    default: Literal,
    migrated_calls: usize,
    preserved_calls: usize,
    checked_base_nodes: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    retained_requirement: Option<Id>,
}

fn mismatch(id: Id, detail: &'static str) -> Failure {
    failure("public_migration_mismatch", id, detail)
}

struct Comparison<'a> {
    base: &'a Graph,
    final_graph: &'a Graph,
    fresh: BTreeSet<Id>,
}

impl<'a> Comparison<'a> {
    fn fresh_node(&mut self, id: Id) -> Outcome<&'a Node> {
        if self.base.nodes.contains_key(&id) || !self.fresh.insert(id) {
            return Err(mismatch(id, "expected a distinct new node"));
        }
        self.final_graph
            .nodes
            .get(&id)
            .ok_or_else(|| mismatch(id, "missing new node"))
    }

    fn expect_fresh(&mut self, id: Id, expected: &Node) -> Outcome<()> {
        if self.fresh_node(id)? != expected {
            return Err(mismatch(id, "new node differs from the migration contract"));
        }
        Ok(())
    }
    fn delegate(
        &mut self,
        wrapper: Id,
        delegate: Id,
        variant: Id,
        params: &[Id],
        default: &Node,
    ) -> Outcome<()> {
        self.expect_fresh(
            wrapper,
            &Node::Block {
                statements: Vec::new(),
            },
        )?;
        let Node::Call { function, args } = self.fresh_node(delegate)? else {
            return Err(mismatch(delegate, "legacy result must delegate directly"));
        };
        let Some(call) = self.final_graph.invocation(*function, args) else {
            return Err(mismatch(delegate, "invalid delegate arguments"));
        };
        let Some((&last, forwarded)) = call.arguments.split_last() else {
            return Err(mismatch(delegate, "missing default argument"));
        };
        if *function != variant || forwarded.len() != params.len() {
            return Err(mismatch(
                delegate,
                "legacy delegate target or arity changed",
            ));
        }
        for (&arg, &binding) in forwarded.iter().zip(params) {
            self.expect_fresh(arg, &Node::Read { binding })?;
        }
        self.expect_fresh(last, default)?;

        Ok(())
    }
}

fn exported_variant(
    base: &Graph,
    final_graph: &Graph,
    owner: Id,
    variant_name: &str,
) -> Outcome<Id> {
    let Node::Module {
        name: module_name,
        functions,
        exports,
        records,
        opaque_records,
        contracts,
        formats,
    } = &base.nodes[&owner]
    else {
        unreachable!()
    };
    let Some(Node::Module {
        name,
        functions: members,
        exports: public,
        records: public_records,
        opaque_records: private_records,
        contracts: preserved_contracts,
        formats: public_formats,
    }) = final_graph.nodes.get(&owner)
    else {
        return Err(mismatch(owner, "module missing"));
    };
    let variant = unique_named(
        members.iter().copied().filter(|id| {
            matches!(&final_graph.nodes[id],
            Node::Function { name, .. } if name == variant_name)
        }),
        "function",
        variant_name,
        Some(owner),
    )?;
    if name != module_name
        || members.split_last() != Some((&variant, functions.as_slice()))
        || public.split_last() != Some((&variant, exports.as_slice()))
        || records != public_records
        || opaque_records != private_records
        || contracts != preserved_contracts
        || formats != public_formats
        || base.entry != final_graph.entry
    {
        return Err(mismatch(
            owner,
            "module interface or program entry changed unexpectedly",
        ));
    }
    Ok(variant)
}

impl PublicMigration {
    /// Both graphs have passed structural and type validation before this check.
    pub(crate) fn check(&self, base: &Graph, final_graph: &Graph) -> Outcome<MigrationReceipt> {
        let (legacy, modules) = public_targets(base, &self.function, &self.caller_modules)?;
        let memberships = base.function_memberships();
        let Some(owner) = memberships.get(&legacy).filter(|m| m.exported) else {
            return Err(mismatch(legacy, "base function must be exported"));
        };
        let literal = self.literal.clone().resolve(base, legacy)?;
        let default = &base.nodes[&literal];
        let value = super::selected_value(default);
        let variant = exported_variant(base, final_graph, owner.module, &self.variant)?;
        let mut check = Comparison {
            base,
            final_graph,
            fresh: BTreeSet::new(),
        };
        let Node::Function {
            name: legacy_name,
            params,
            returns,
            body,
            result,
            borrows_from,
        } = &base.nodes[&legacy]
        else {
            unreachable!()
        };
        let Node::Function {
            params: lifted,
            body: implementation,
            result: expression,
            returns: new_returns,
            ..
        } = check.fresh_node(variant)?
        else {
            unreachable!()
        };
        let Some((&parameter, prefix)) = lifted.split_last() else {
            return Err(mismatch(variant, "missing parameter"));
        };
        if (implementation, expression, new_returns) != (body, result, returns)
            || prefix.len() != params.len()
            || base.result_borrow_parameter(legacy) != final_graph.result_borrow_parameter(variant)
        {
            return Err(mismatch(
                variant,
                "expected the original implementation and one additional parameter",
            ));
        }
        if params
            .iter()
            .any(|id| matches!(&base.nodes[id], Node::Parameter {name, ..} if name == &self.name))
        {
            return Err(mismatch(legacy, "new parameter name already exists"));
        }
        let mut bindings = BTreeMap::new();
        for (&old, &new) in params.iter().zip(prefix) {
            check.expect_fresh(new, &base.nodes[&old])?;
            bindings.insert(old, new);
        }
        check.expect_fresh(parameter, &Node::parameter(self.name.clone(), value.ty()))?;
        let Some(Node::Function {
            name,
            params: kept,
            returns: ret,
            body: wrapper,
            result: delegate,
            borrows_from: kept_borrow,
        }) = final_graph.nodes.get(&legacy)
        else {
            return Err(mismatch(legacy, "legacy function missing"));
        };
        if (name, kept, ret, kept_borrow) != (legacy_name, params, returns, borrows_from) {
            return Err(mismatch(legacy, "legacy interface changed"));
        }
        check.delegate(*wrapper, *delegate, variant, params, default)?;

        let sites = base.call_sites(legacy);
        let mut migrated_calls = 0;
        for (&id, old) in &base.nodes {
            if id == legacy || id == owner.module {
                continue;
            }
            let actual = final_graph.nodes.get(&id);
            let valid = match old {
                _ if id == literal => actual == Some(&Node::Read { binding: parameter }),
                Node::Read { binding } if bindings.contains_key(binding) => {
                    actual
                        == Some(&Node::Read {
                            binding: bindings[binding],
                        })
                }
                Node::Call { args, .. }
                    if sites
                        .get(&id)
                        .and_then(|caller| memberships.get(caller))
                        .is_some_and(|member| modules.contains(&member.module)) =>
                {
                    let Some(Node::Call {
                        function,
                        args: new_args,
                    }) = actual
                    else {
                        return Err(mismatch(id, "selected call removed or bypassed"));
                    };
                    let Some(renamed) = final_graph.invocation(*function, new_args) else {
                        return Err(mismatch(id, "invalid migrated call arguments"));
                    };
                    let Some((&extra, original)) = renamed.arguments.split_last() else {
                        return Err(mismatch(id, "missing default argument"));
                    };
                    check.expect_fresh(extra, default)?;
                    migrated_calls += 1;
                    *function == variant
                        && base.call_arguments(id).is_some_and(|args| original == args)
                        && args.values().chain([extra]).eq(new_args.values())
                }
                _ => actual == Some(old),
            };
            if !valid {
                return Err(mismatch(
                    id,
                    "base node changed outside the requested transformation",
                ));
            }
        }
        // The only allowed extra root is the requested persistent forwarding contract.
        let mut extra = final_graph
            .nodes
            .iter()
            .filter(|(id, _)| !base.nodes.contains_key(id) && !check.fresh.contains(id));
        let retained_requirement = if let Some(expected) = &self.retain_delegation {
            match extra.next() {
                Some((
                    &id,
                    Node::Requirement {
                        retained: true,
                        statement,
                        targets,
                        delegation: Some(Delegation::Default { function, default }),
                        allowed_file_effects: None,
                        file_read_limits: None,
                        publish_output_on_success: None,
                        forbid_calls: None,
                        parameter_flow: None,
                        preserve_reference: false,
                        preserve_result_from: None,
                        postcondition: None,
                        expected_result: None,
                        substitute: None,
                        exit_code: None,
                        inputs,
                        files: None,
                        streams: None,
                        argv: None,
                        arguments: None,
                    },
                )) if statement == expected
                    && targets.as_slice() == [legacy]
                    && inputs.is_empty()
                    && *function == variant
                    && *default == value =>
                {
                    Some(id)
                }
                _ => {
                    return Err(mismatch(
                        legacy,
                        "missing or changed retained forwarding requirement",
                    ));
                }
            }
        } else {
            None
        };
        if final_graph.nodes.len()
            != base.nodes.len() + check.fresh.len() + usize::from(retained_requirement.is_some())
        {
            let (&id, _) = extra.next().expect("an unmatched node remains");
            return Err(mismatch(id, "unexpected additional node"));
        }
        Ok(MigrationReceipt {
            base_revision: base.revision,
            legacy,
            variant,
            default: value,
            migrated_calls,
            preserved_calls: sites.len() - migrated_calls,
            checked_base_nodes: base.nodes.len(),
            retained_requirement,
        })
    }
}
