use std::ops::Range;
use syn::{Expr, Item, Pat, Stmt, UseTree};

/// Prove the all-rows branch consumes a compile-time range in this Rust subset.
pub(super) fn is_fixed(source: &str, policy: &str, declaration: &Range<usize>) -> bool {
    let (Ok(main), Ok(policy)) = (syn::parse_file(source), syn::parse_file(policy)) else {
        return false;
    };
    if !main.attrs.is_empty() || !policy.attrs.is_empty() || !policy.items.iter().all(policy_item) {
        return false;
    }
    let Some(Item::Fn(rows)) = policy.items.iter().find(|item| {
        matches!(item, Item::Fn(function) if function.sig.ident.span().byte_range() == *declaration)
    }) else {
        return false;
    };
    let [Stmt::Local(local), Stmt::Expr(Expr::Match(limit), None)] = rows.block.stmts.as_slice()
    else {
        return false;
    };
    let (Pat::Ident(binding), Some(value)) = (&local.pat, &local.init) else {
        return false;
    };
    let [bounded, all] = limit.arms.as_slice() else {
        return false;
    };
    let (Pat::TupleStruct(bounded_pattern), Pat::Path(all_pattern), Expr::MethodCall(collect)) =
        (&bounded.pat, &all.pat, all.body.as_ref())
    else {
        return false;
    };
    if !rows.attrs.is_empty()
        || !local.attrs.is_empty()
        || !limit.attrs.is_empty()
        || !binding.attrs.is_empty()
        || binding.by_ref.is_some()
        || binding.mutability.is_some()
        || binding.subpat.is_some()
        || value.diverge.is_some()
        || !is_ident(&limit.expr, "limit")
        || !bounded.attrs.is_empty()
        || !all.attrs.is_empty()
        || !is_variant(&bounded_pattern.path, "AtMost")
        || !is_variant(&all_pattern.path, "All")
        || !collect.attrs.is_empty()
        || !is_ident(&collect.receiver, &binding.ident.to_string())
        || collect.method != "collect"
        || collect.turbofish.is_some()
        || !collect.args.is_empty()
    {
        return false;
    }
    fixed_range(&value.expr, &policy.items, policy.items.len())
}

fn is_ident(expression: &Expr, name: &str) -> bool {
    matches!(expression, Expr::Path(path) if path.attrs.is_empty() && path.qself.is_none() && path.path.is_ident(name))
}

fn is_variant(path: &syn::Path, variant: &str) -> bool {
    path.leading_colon.is_none()
        && path.segments.len() == 2
        && path.segments[0].ident == "RowLimit"
        && path.segments[1].ident == variant
}

fn policy_item(item: &Item) -> bool {
    match item {
        Item::Fn(_) | Item::Const(_) => true,
        Item::Enum(item) => item.ident == "RowLimit",
        Item::Mod(module) => module.attrs.is_empty() && module.content.is_some(),
        Item::Use(import) => {
            import.attrs.is_empty()
                && import.leading_colon.is_none()
                && local_import(&import.tree).is_some()
        }
        _ => false,
    }
}

fn local_import(tree: &UseTree) -> Option<(&syn::Ident, &syn::Ident)> {
    let UseTree::Path(path) = tree else {
        return None;
    };
    if path.ident != "self" {
        return None;
    }
    match path.tree.as_ref() {
        UseTree::Name(name) => Some((&name.ident, &name.ident)),
        UseTree::Rename(rename) => Some((&rename.ident, &rename.rename)),
        _ => None,
    }
}

fn fixed_range(expression: &Expr, items: &[Item], remaining: usize) -> bool {
    match expression {
        Expr::Range(range) => {
            range.attrs.is_empty()
                && [range.start.as_deref(), range.end.as_deref()]
                    .into_iter()
                    .all(|bound| matches!(bound, Some(Expr::Lit(lit)) if lit.attrs.is_empty() && matches!(lit.lit, syn::Lit::Int(_))))
        }
        Expr::Call(call) if remaining > 0 && call.attrs.is_empty() && call.args.is_empty() => {
            let Expr::Path(callee) = call.func.as_ref() else { return false };
            let Some(name) = callee.path.get_ident() else { return false };
            if !callee.attrs.is_empty() || callee.qself.is_some() {
                return false;
            }
            let local = items.iter().find_map(|item| {
                let Item::Use(import) = item else { return None };
                let (target, alias) = local_import(&import.tree)?;
                (alias == name).then_some(target)
            }).unwrap_or(name);
            items.iter().any(|item| {
                matches!(item, Item::Fn(function) if function.sig.ident == *local
                    && function.attrs.is_empty()
                    && matches!(function.block.stmts.as_slice(), [Stmt::Expr(body, None)]
                        if fixed_range(body, items, remaining - 1)))
            })
        }
        _ => false,
    }
}
