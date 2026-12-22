use super::ROW_LIMIT;
use std::ops::Range;
use syn::{Expr, FnArg, Item, Pat, Stmt, Visibility, spanned::Spanned, visit::Visit};

pub(super) struct Forwarder {
    name: Range<usize>,
    parameter_type: Range<usize>,
    original_type_len: usize,
}

#[derive(Default)]
pub(super) struct Changes(Vec<Forwarder>);

impl Changes {
    pub(super) fn contains_declaration(&self, name: &Range<usize>) -> bool {
        self.0.iter().any(|forwarder| forwarder.name == *name)
    }

    pub(super) fn original_range(&self, site: &Range<usize>) -> Range<usize> {
        let shift = self
            .0
            .iter()
            .filter(|forwarder| forwarder.parameter_type.end <= site.start)
            .map(|forwarder| forwarder.original_type_len as isize - ROW_LIMIT.len() as isize)
            .sum();
        shifted(site, shift)
    }

    pub(super) fn apply(&mut self, trial: &mut String, mut forwarders: Vec<Forwarder>) {
        forwarders.sort_by_key(|forwarder| forwarder.parameter_type.start);
        forwarders.dedup_by(|a, b| a.parameter_type == b.parameter_type);
        for mut forwarder in forwarders.into_iter().rev() {
            let range = forwarder.parameter_type.clone();
            trial.replace_range(range.clone(), ROW_LIMIT);
            let delta = ROW_LIMIT.len() as isize - range.len() as isize;
            for existing in &mut self.0 {
                for site in [&mut existing.name, &mut existing.parameter_type] {
                    if site.start >= range.end {
                        *site = shifted(site, delta);
                    }
                }
            }
            forwarder.parameter_type = range.start..range.start + ROW_LIMIT.len();
            self.0.push(forwarder);
        }
    }
}

fn shifted(range: &Range<usize>, delta: isize) -> Range<usize> {
    range.start.checked_add_signed(delta).unwrap()..range.end.checked_add_signed(delta).unwrap()
}

pub(super) fn find(source: &str, policy: &str, mismatch: &Range<usize>) -> Option<Forwarder> {
    let file = syn::parse_file(source).ok()?;
    let policy = syn::parse_file(policy).ok()?;
    for item in &file.items {
        let Item::Fn(function) = item else { continue };
        let signature = &function.sig;
        if !matches!(function.vis, Visibility::Inherited)
            || !function.attrs.is_empty()
            || signature.constness.is_some()
            || signature.asyncness.is_some()
            || !matches!(signature.safety, syn::Safety::Default)
            || signature.abi.is_some()
            || signature.variadic.is_some()
            || !signature.generics.params.is_empty()
            || signature.generics.where_clause.is_some()
            || signature.inputs.len() != 1
        {
            continue;
        }
        let Some(FnArg::Typed(parameter)) = signature.inputs.first() else {
            continue;
        };
        let Pat::Ident(binding) = parameter.pat.as_ref() else {
            continue;
        };
        let parameter_type = parameter.ty.span().byte_range();
        if binding.by_ref.is_some()
            || binding.mutability.is_some()
            || binding.subpat.is_some()
            || !matches!(
                source.get(parameter_type.clone()),
                Some("Option<u32>" | "::core::option::Option<u32>")
            )
        {
            continue;
        }
        let [Stmt::Expr(Expr::Call(call), None)] = function.block.stmts.as_slice() else {
            continue;
        };
        let Expr::Path(_) = call.func.as_ref() else {
            continue;
        };
        let Some(Expr::Path(argument)) = call.args.first() else {
            continue;
        };
        if call.args.len() != 1
            || argument.qself.is_some()
            || !argument.path.is_ident(&binding.ident)
            || argument.span().byte_range() != *mismatch
        {
            continue;
        }
        let name = signature.ident.span().byte_range();
        let mut uses = DirectUses {
            name: signature.ident.to_string(),
            allowed: vec![name.clone()],
            closed: true,
        };
        uses.visit_file(&file);
        uses.allowed.clear();
        uses.visit_file(&policy);
        return uses.closed.then_some(Forwarder {
            name,
            original_type_len: parameter_type.len(),
            parameter_type,
        });
    }
    None
}

struct DirectUses {
    name: String,
    allowed: Vec<Range<usize>>,
    closed: bool,
}

impl<'ast> Visit<'ast> for DirectUses {
    fn visit_ident(&mut self, ident: &'ast syn::Ident) {
        let spelling = ident.to_string();
        let spelling = spelling.trim_start_matches("r#");
        if spelling == "Option"
            || (spelling == self.name.trim_start_matches("r#")
                && !self.allowed.contains(&ident.span().byte_range()))
        {
            self.closed = false;
        }
    }

    fn visit_path_segment(&mut self, segment: &'ast syn::PathSegment) {
        if segment.ident.to_string().trim_start_matches("r#") != "Option" {
            self.visit_ident(&segment.ident);
        }
        self.visit_path_arguments(&segment.arguments);
    }

    fn visit_use_glob(&mut self, _: &'ast syn::UseGlob) {
        self.closed = false;
    }

    fn visit_item_extern_crate(&mut self, _: &'ast syn::ItemExternCrate) {
        self.closed = false;
    }

    fn visit_expr_call(&mut self, call: &'ast syn::ExprCall) {
        if let Expr::Path(path) = call.func.as_ref()
            && path.qself.is_none()
            && let Some(callee) = path.path.segments.last()
        {
            self.allowed.push(callee.ident.span().byte_range());
            self.visit_expr(&call.func);
            self.allowed.pop();
            for argument in &call.args {
                self.visit_expr(argument);
            }
        } else {
            syn::visit::visit_expr_call(self, call);
        }
    }

    fn visit_attribute(&mut self, attribute: &'ast syn::Attribute) {
        if !attribute.path().is_ident("derive") {
            self.closed = false;
        }
        syn::visit::visit_attribute(self, attribute);
    }

    fn visit_item_mod(&mut self, module: &'ast syn::ItemMod) {
        if module.content.is_none() && module.ident != "policy" {
            self.closed = false;
        }
        syn::visit::visit_item_mod(self, module);
    }

    fn visit_macro(&mut self, invocation: &'ast syn::Macro) {
        if !["assert_eq", "vec"]
            .iter()
            .any(|name| invocation.path.is_ident(name))
            || tokens_contain_ident(invocation.tokens.clone(), &self.name)
        {
            self.closed = false;
        }
        syn::visit::visit_macro(self, invocation);
    }
}

fn tokens_contain_ident(tokens: proc_macro2::TokenStream, name: &str) -> bool {
    use proc_macro2::TokenTree;
    tokens.into_iter().any(|token| match token {
        TokenTree::Ident(ident) => {
            ident.to_string().trim_start_matches("r#") == name.trim_start_matches("r#")
        }
        TokenTree::Group(group) => tokens_contain_ident(group.stream(), name),
        _ => false,
    })
}
