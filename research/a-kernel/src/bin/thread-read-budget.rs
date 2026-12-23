use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::ops::Range;
use std::{env, fs, process::ExitCode};
use syn::{Expr, FnArg, Item, ItemFn, Pat, Visibility, spanned::Spanned, visit::Visit};

const SCOPE: &str = "read_scope";
const SCOPE_TYPE: &str = "&mut crate::source::ReadScope";
const READ: &str = "crate::source::read";
const READ_SCOPED: &str = "crate::source::read_scoped";

enum Target {
    Local(String),
    Read,
}

struct Call {
    target: Target,
    path: Range<usize>,
    argument: usize,
    has_arguments: bool,
}

#[derive(Default)]
struct Calls {
    direct: Vec<Call>,
    problem: Option<String>,
}

fn path_name(path: &syn::ExprPath) -> String {
    path.path
        .segments
        .iter()
        .map(|part| part.ident.to_string())
        .collect::<Vec<_>>()
        .join("::")
}

impl Calls {
    fn reject(&mut self, reason: impl Into<String>) {
        if self.problem.is_none() {
            self.problem = Some(reason.into());
        }
    }
}

impl<'ast> Visit<'ast> for Calls {
    fn visit_expr(&mut self, expression: &'ast Expr) {
        match expression {
            Expr::Binary(_)
            | Expr::Block(_)
            | Expr::Call(_)
            | Expr::Group(_)
            | Expr::If(_)
            | Expr::Let(_)
            | Expr::Lit(_)
            | Expr::Match(_)
            | Expr::Paren(_)
            | Expr::Path(_)
            | Expr::Return(_)
            | Expr::Try(_)
            | Expr::Unary(_) => syn::visit::visit_expr(self, expression),
            _ => self.reject("expression outside the scoped module's supported syntax"),
        }
    }

    fn visit_expr_call(&mut self, call: &'ast syn::ExprCall) {
        for input in &call.args {
            self.visit_expr(input);
        }
        for attr in &call.attrs {
            self.visit_attribute(attr);
        }

        let Expr::Path(path) = call.func.as_ref() else {
            self.reject("indirect call in the scoped module");
            return;
        };
        if path.qself.is_some()
            || path.path.leading_colon.is_some()
            || path
                .path
                .segments
                .iter()
                .any(|part| !part.arguments.is_empty())
        {
            self.reject("unsupported call path in the scoped module");
            return;
        }
        let name = path_name(path);
        let target = if name == READ {
            Target::Read
        } else if let Some(name) = name
            .strip_prefix("self::")
            .filter(|name| !name.contains("::"))
        {
            Target::Local(name.to_owned())
        } else {
            self.reject(format!("unresolved call to {name}"));
            return;
        };
        self.direct.push(Call {
            target,
            path: path.span().byte_range(),
            argument: call.args.last().map_or_else(
                || call.paren_token.span.open().byte_range().end,
                |arg| arg.span().byte_range().end,
            ),
            has_arguments: !call.args.is_empty(),
        });
    }

    fn visit_expr_path(&mut self, path: &'ast syn::ExprPath) {
        let name = path_name(path);
        if name == READ || name.starts_with("self::") {
            self.reject(format!("function {name} is used as a value"));
        } else if name.contains("::")
            && !matches!(
                name.as_str(),
                "crate::source::ReadFailure::Missing" | "crate::source::ReadFailure::Exhausted"
            )
        {
            self.reject(format!("unresolved value path {name}"));
        }
        syn::visit::visit_expr_path(self, path);
    }

    fn visit_ident(&mut self, ident: &'ast syn::Ident) {
        if ident.to_string().trim_start_matches("r#") == SCOPE {
            self.reject("the scope parameter already occurs in the source");
        }
    }

    fn visit_item(&mut self, _: &'ast Item) {
        self.reject("nested item in the scoped module");
    }

    fn visit_attribute(&mut self, _: &'ast syn::Attribute) {
        self.reject("attribute in the scoped module");
    }

    fn visit_macro(&mut self, _: &'ast syn::Macro) {
        self.reject("macro in the scoped module");
    }
}

struct Function<'a> {
    item: &'a ItemFn,
    inputs: Vec<String>,
    calls: Vec<Call>,
}

fn ordinary_type(ty: &syn::Type, allow_read_result: bool) -> bool {
    let syn::Type::Path(ty) = ty else {
        return false;
    };
    if ty.qself.is_some()
        || ty.path.leading_colon.is_some()
        || ty
            .path
            .segments
            .iter()
            .any(|part| !part.arguments.is_empty())
    {
        return false;
    }
    if ty.path.is_ident("u8") {
        return true;
    }
    allow_read_result
        && ty
            .path
            .segments
            .iter()
            .map(|part| part.ident.to_string())
            .eq(["crate", "source", "ReadResult"])
}

impl<'a> Function<'a> {
    fn inspect(item: &'a ItemFn) -> Result<Self, String> {
        let signature = &item.sig;
        if !item.attrs.is_empty()
            || !matches!(item.vis, Visibility::Public(_) | Visibility::Inherited)
            || signature.constness.is_some()
            || signature.asyncness.is_some()
            || !matches!(signature.safety, syn::Safety::Default)
            || signature.abi.is_some()
            || signature.variadic.is_some()
            || !signature.generics.params.is_empty()
            || signature.generics.where_clause.is_some()
        {
            return Err(format!("unsupported declaration {}", signature.ident));
        }
        if !matches!(&signature.output, syn::ReturnType::Type(_, ty) if ordinary_type(ty, true)) {
            return Err(format!("unsupported return type on {}", signature.ident));
        }
        let inputs = signature
            .inputs
            .iter()
            .map(|arg| match arg {
                FnArg::Typed(typed)
                    if typed.attrs.is_empty() && ordinary_type(&typed.ty, false) =>
                {
                    match typed.pat.as_ref() {
                        Pat::Ident(binding)
                            if binding.attrs.is_empty()
                                && binding.by_ref.is_none()
                                && binding.mutability.is_none()
                                && binding.subpat.is_none() =>
                        {
                            Ok(binding.ident.to_string())
                        }
                        _ => Err("only plain parameter names are supported".to_owned()),
                    }
                }
                _ => Err("only plain u8 parameters are supported".to_owned()),
            })
            .collect::<Result<_, _>>()
            .map_err(|error| format!("{}: {error}", signature.ident))?;
        let mut calls = Calls::default();
        calls.visit_signature(signature);
        calls.visit_block(&item.block);
        if let Some(problem) = calls.problem {
            return Err(format!("{}: {problem}", signature.ident));
        }
        Ok(Self {
            item,
            inputs,
            calls: calls.direct,
        })
    }

    fn public(&self) -> bool {
        matches!(self.item.vis, Visibility::Public(_))
    }
}

fn rewrite(source: &str, protected: &str) -> Result<String, String> {
    let file = syn::parse_file(source).map_err(|error| error.to_string())?;
    if !file.attrs.is_empty() {
        return Err("module attributes are outside the rewrite".into());
    }
    let mut functions = BTreeMap::new();
    for item in &file.items {
        let Item::Fn(item) = item else {
            return Err("expected a module of ordinary functions".into());
        };
        if functions
            .insert(item.sig.ident.to_string(), Function::inspect(item)?)
            .is_some()
        {
            return Err("duplicate function name".into());
        }
    }
    let mut predecessors: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
    let mut pending = VecDeque::new();
    for (name, function) in &functions {
        for call in &function.calls {
            match &call.target {
                Target::Read => pending.push_back(name.as_str()),
                Target::Local(callee) if functions.contains_key(callee) => {
                    predecessors.entry(callee).or_default().push(name);
                }
                Target::Local(callee) => return Err(format!("missing declaration self::{callee}")),
            }
        }
    }
    let mut affected = BTreeSet::new();
    while let Some(name) = pending.pop_front() {
        if affected.insert(name)
            && let Some(callers) = predecessors.get(name)
        {
            pending.extend(callers.iter().copied());
        }
    }
    if !affected.contains(protected) || !functions[protected].public() {
        return Err("the protected entry must be public and reach a read".into());
    }

    let mut reachable = BTreeSet::new();
    let mut pending = vec![protected];
    while let Some(name) = pending.pop() {
        if reachable.insert(name) {
            pending.extend(
                functions[name]
                    .calls
                    .iter()
                    .filter_map(|call| match &call.target {
                        Target::Local(callee) => Some(callee.as_str()),
                        Target::Read => None,
                    }),
            );
        }
    }
    affected.retain(|name| reachable.contains(name));

    let called_from_outside = |name| {
        predecessors
            .get(name)
            .is_some_and(|callers| callers.iter().any(|caller| !affected.contains(caller)))
    };
    if called_from_outside(protected) {
        return Err("the protected entry has an unscoped caller".into());
    }
    let mut renamed = BTreeMap::new();
    for &name in &affected {
        if name != protected && (functions[name].public() || called_from_outside(name)) {
            let inner_name = format!("{name}_with_read_scope");
            if functions.contains_key(&inner_name) {
                return Err(format!(
                    "generated function would collide with {inner_name}"
                ));
            }
            renamed.insert(name, inner_name);
        }
    }

    let mut edits = Vec::new();
    for &name in &affected {
        let function = &functions[name];
        let sig = &function.item.sig;
        let at = sig.inputs.last().map_or_else(
            || sig.paren_token.span.open().byte_range().end,
            |arg| arg.span().byte_range().end,
        );
        let separator = if sig.inputs.is_empty() { "" } else { ", " };
        edits.push((at..at, format!("{separator}{SCOPE}: {SCOPE_TYPE}")));

        if let Some(inner_name) = renamed.get(name) {
            let head_start = if function.public() {
                function.item.vis.span().byte_range().start
            } else {
                sig.fn_token.span().byte_range().start
            };
            let head_end = function
                .item
                .block
                .brace_token
                .span
                .open()
                .byte_range()
                .start;
            let header = &source[head_start..head_end];
            let mut arguments = function.inputs.clone();
            arguments.push(format!("&mut {SCOPE}"));
            let wrapper = format!(
                "{header}{{\n    let mut {SCOPE} = crate::source::ReadScope::unmetered();\n    self::{inner_name}({})\n}}\n\n",
                arguments.join(", ")
            );
            let wrapper_range = if function.public() {
                function.item.vis.span().byte_range()
            } else {
                head_start..head_start
            };
            edits.push((wrapper_range, wrapper));
            edits.push((sig.ident.span().byte_range(), inner_name.clone()));
        }

        for call in &function.calls {
            match &call.target {
                Target::Read => edits.push((call.path.clone(), READ_SCOPED.into())),
                Target::Local(callee) if !affected.contains(callee.as_str()) => continue,
                Target::Local(callee) => {
                    if let Some(inner_name) = renamed.get(callee.as_str()) {
                        edits.push((call.path.clone(), format!("self::{inner_name}")));
                    }
                }
            }
            let separator = if call.has_arguments { ", " } else { "" };
            edits.push((call.argument..call.argument, format!("{separator}{SCOPE}")));
        }
    }
    edits.sort_by_key(|(range, _)| (range.start, range.end));
    let mut candidate = source.to_owned();
    for (range, replacement) in edits.into_iter().rev() {
        candidate.replace_range(range, &replacement);
    }
    Ok(candidate)
}

fn run() -> Result<(), String> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [source, protected] = args.as_slice() else {
        return Err("usage: thread-read-budget MODULE.rs PROTECTED_ENTRY".into());
    };
    let protected = protected.to_str().ok_or("expected a Rust function name")?;
    let source = fs::read_to_string(source).map_err(|error| error.to_string())?;
    print!("{}", rewrite(&source, protected)?);
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
