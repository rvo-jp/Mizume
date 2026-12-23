use std::{
    collections::{BTreeMap, BTreeSet},
    error::Error,
    fs,
    ops::Range,
};

use syn::{
    Expr, ExprCall, ExprPath, Item, ItemFn, Signature, Stmt, Visibility, parse_quote,
    spanned::Spanned,
};

struct Handler {
    entry: bool,
    guards: Vec<usize>,
    last_guard_before_effect: Option<usize>,
    observes: bool,
    next: Option<String>,
}

fn read_handler(
    function: ItemFn,
    spans: &mut Vec<Range<usize>>,
) -> Result<(String, Handler), Box<dyn Error>> {
    let name = function.sig.ident.to_string();
    let expected: Signature = parse_quote!(fn handler(value: u8, trace: &mut crate::Trace) -> Result<(), crate::Rejected>);
    let mut signature = function.sig;
    signature.ident = expected.ident.clone();
    if signature != expected || !function.attrs.is_empty() {
        return Err(format!("{name}: expected an unannotated report handler").into());
    }
    let entry = match function.vis {
        Visibility::Public(_) => true,
        Visibility::Inherited => false,
        _ => return Err(format!("{name}: unsupported visibility").into()),
    };

    let validate: Stmt = parse_quote!(crate::validate(value)?;);
    let attempt: Stmt = parse_quote!(crate::attempt(trace););
    let publish: Expr = parse_quote!(crate::publish(value, trace));
    let Some((tail, statements)) = function.block.stmts.split_last() else {
        return Err(format!("{name}: missing tail call").into());
    };

    let mut handler = Handler {
        entry,
        guards: Vec::new(),
        last_guard_before_effect: None,
        observes: false,
        next: None,
    };
    for statement in statements {
        if *statement == validate {
            let guard = spans.len();
            spans.push(statement.span().byte_range());
            handler.guards.push(guard);
            if !handler.observes {
                handler.last_guard_before_effect = Some(guard);
            }
        } else if *statement == attempt {
            handler.observes = true;
        } else {
            return Err(format!("{name}: unsupported statement before the tail call").into());
        }
    }

    if matches!(tail, Stmt::Expr(expression, None) if *expression == publish) {
        handler.observes = true;
    } else if let Stmt::Expr(
        Expr::Call(ExprCall {
            func, args, attrs, ..
        }),
        None,
    ) = tail
    {
        let Expr::Path(ExprPath {
            attrs: path_attrs,
            qself: None,
            path,
        }) = func.as_ref()
        else {
            return Err(format!("{name}: expected a direct handler call").into());
        };
        let Some(next) = path.get_ident() else {
            return Err(format!("{name}: references outside this module are unsupported").into());
        };
        if !attrs.is_empty() || !path_attrs.is_empty() || *args != parse_quote!(value, trace) {
            return Err(format!("{name}: the tail call must keep the original input").into());
        }
        handler.next = Some(next.to_string());
    } else {
        return Err(format!("{name}: expected an unmodified tail call").into());
    }
    Ok((name, handler))
}

fn rewrite(source: &str) -> Result<String, Box<dyn Error>> {
    let file = syn::parse_file(source)?;
    if file.shebang.is_some() || !file.attrs.is_empty() {
        return Err("expected a closed, unannotated handler module".into());
    }
    let mut spans = Vec::new();
    let mut handlers = BTreeMap::new();
    for item in file.items {
        let Item::Fn(function) = item else {
            return Err("expected handler functions only".into());
        };
        let (name, handler) = read_handler(function, &mut spans)?;
        if handlers.insert(name.clone(), handler).is_some() {
            return Err(format!("duplicate handler {name}").into());
        }
    }
    if handlers.values().all(|handler| !handler.entry) {
        return Err("no public report handler".into());
    }

    let mut keep = BTreeSet::new();
    let mut in_scope = BTreeSet::new();
    for (entry, _) in handlers.iter().filter(|(_, handler)| handler.entry) {
        let mut seen = BTreeSet::new();
        let mut current = Some(entry.as_str());
        let mut latest = None;
        let mut observed = false;
        while let Some(name) = current {
            if !seen.insert(name) {
                return Err(format!("{entry}: cyclic handler path through {name}").into());
            }
            let handler = handlers
                .get(name)
                .ok_or_else(|| format!("{entry}: unknown handler {name}"))?;
            in_scope.extend(handler.guards.iter().copied());

            if !observed {
                latest = handler.last_guard_before_effect.or(latest);
                if handler.observes {
                    // Paths that share a guard share the remaining tail calls.
                    keep.insert(latest.ok_or_else(|| {
                        format!("{entry}: visible work at {name} can precede validation")
                    })?);
                    observed = true;
                }
            }
            current = handler.next.as_deref();
        }
    }

    let mut updated = source.to_owned();
    for guard in in_scope.iter().rev().filter(|guard| !keep.contains(guard)) {
        let range = spans[*guard].clone();
        let line_start = source[..range.start]
            .rfind('\n')
            .map_or(0, |index| index + 1);
        let line_end = source[range.end..]
            .find('\n')
            .map_or(source.len(), |offset| range.end + offset + 1);
        let edit = if source[line_start..range.start].trim().is_empty()
            && source[range.end..line_end].trim().is_empty()
        {
            line_start..line_end
        } else {
            range
        };
        updated.replace_range(edit, "");
    }
    Ok(updated)
}

fn main() -> Result<(), Box<dyn Error>> {
    let path = std::env::args_os()
        .nth(1)
        .ok_or("expected the handler file")?;
    let source = fs::read_to_string(path)?;
    print!("{}", rewrite(&source)?);
    Ok(())
}
