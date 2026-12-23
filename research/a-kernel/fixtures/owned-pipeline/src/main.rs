use std::{collections::BTreeMap, error::Error, fs};

use proc_macro2::TokenStream;
use quote::{format_ident, quote};
use syn::{Attribute, Fields, FnArg, Ident, Item, ItemFn, ItemStruct, ReturnType, Type, TypePath};

#[derive(Clone, Debug, PartialEq, Eq)]
enum Place {
    Input,
    Field(Ident),
    Output(usize),
}

impl Place {
    fn overlaps(&self, other: &Self) -> bool {
        self == other
            || matches!(
                (self, other),
                (Self::Input, Self::Field(_)) | (Self::Field(_), Self::Input)
            )
    }

    fn expression(&self, stages: &[Stage]) -> TokenStream {
        match self {
            Self::Input => quote!(input),
            Self::Field(field) => quote!(input.#field),
            Self::Output(index) => {
                let name = format_ident!("{}_value", stages[*index].name);
                quote!(#name)
            }
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Access {
    Borrow,
    Move,
}

struct Parameter {
    role: String,
    access: Access,
}

struct Stage {
    name: Ident,
    inputs: Vec<Parameter>,
    output: String,
}

struct Use {
    place: Place,
    access: Access,
}

type Prerequisites = BTreeMap<usize, BTreeMap<usize, String>>;

fn documentation_only(attributes: &[Attribute]) -> bool {
    attributes
        .iter()
        .all(|attribute| attribute.path().is_ident("doc"))
}

fn local_type(ty: &Type, declarations: &BTreeMap<String, ItemStruct>) -> Result<String, String> {
    let Type::Path(TypePath { qself: None, path }) = ty else {
        return Err("expected a local nominal type".into());
    };
    let name = path
        .get_ident()
        .ok_or("expected an unqualified local type")?
        .to_string();
    if !declarations.contains_key(&name) {
        return Err(format!("no local type declaration for {name}"));
    }
    Ok(name)
}

fn stage(function: ItemFn, declarations: &BTreeMap<String, ItemStruct>) -> Result<Stage, String> {
    let sig = function.sig;
    if !documentation_only(&function.attrs)
        || !sig.generics.params.is_empty()
        || sig.generics.where_clause.is_some()
        || sig.asyncness.is_some()
        || sig.unsafety.is_some()
        || sig.abi.is_some()
        || sig.variadic.is_some()
    {
        return Err(format!(
            "{}: expected a plain synchronous function",
            sig.ident
        ));
    }
    let ReturnType::Type(_, ty) = sig.output else {
        return Err(format!("{}: expected an owned output", sig.ident));
    };
    let mut inputs = Vec::new();
    for input in sig.inputs {
        let FnArg::Typed(parameter) = input else {
            return Err(format!(
                "{}: methods are outside the assembly scope",
                sig.ident
            ));
        };
        if !documentation_only(&parameter.attrs) {
            return Err(format!("{}: unsupported parameter attribute", sig.ident));
        }
        let (access, ty) = match parameter.ty.as_ref() {
            Type::Reference(reference)
                if reference.mutability.is_none() && reference.lifetime.is_none() =>
            {
                (Access::Borrow, reference.elem.as_ref())
            }
            other => (Access::Move, other),
        };
        inputs.push(Parameter {
            role: local_type(ty, declarations)?,
            access,
        });
    }
    Ok(Stage {
        name: sig.ident,
        inputs,
        output: local_type(&ty, declarations)?,
    })
}

fn resolve(
    role: &str,
    providers: &BTreeMap<String, Vec<Place>>,
    stages: &[Stage],
) -> Result<Place, String> {
    match providers.get(role).map(Vec::as_slice) {
        Some([place]) => Ok(place.clone()),
        None => Err(format!("no source for {role}")),
        Some(places) => {
            let options = places
                .iter()
                .map(|place| place.expression(stages).to_string())
                .collect::<Vec<_>>();
            Err(format!(
                "more than one source for {role}: {}",
                options.join(", ")
            ))
        }
    }
}

fn cycle(stages: &[Stage], before: &Prerequisites) -> String {
    let mut positions = BTreeMap::new();
    let mut edges = Vec::new();
    let mut next = *before.first_key_value().expect("cyclic graph").0;
    loop {
        if let Some(start) = positions.insert(next, edges.len()) {
            return format!(
                "dependency or ownership cycle: {}",
                edges[start..].join(" / ")
            );
        }
        let (&prior, reason) = before[&next].first_key_value().expect("no remaining root");
        edges.push(format!(
            "{} before {} ({reason})",
            stages[prior].name, stages[next].name
        ));
        next = prior;
    }
}

fn order(stages: &[Stage], calls: &BTreeMap<usize, Vec<Use>>) -> Result<Vec<usize>, String> {
    let mut before = Prerequisites::new();
    let mut uses = Vec::new();
    for (&index, arguments) in calls {
        let prerequisites = before.entry(index).or_default();
        for argument in arguments {
            if let Place::Output(other) = argument.place {
                prerequisites.insert(other, format!("produces {}", stages[other].output));
            }
            uses.push((index, argument));
        }
    }
    for (position, &(first, left)) in uses.iter().enumerate() {
        for &(second, right) in &uses[position + 1..] {
            if !left.place.overlaps(&right.place) {
                continue;
            }
            let (borrower, borrowed, mover, moved) = match (left.access, right.access) {
                (Access::Borrow, Access::Borrow) => continue,
                (Access::Move, Access::Move) => {
                    return Err(format!(
                        "both {} and {} consume overlapping parts of the same value",
                        stages[first].name, stages[second].name
                    ));
                }
                (Access::Borrow, Access::Move) => (first, left, second, right),
                (Access::Move, Access::Borrow) => (second, right, first, left),
            };
            before
                .entry(mover)
                .or_default()
                .entry(borrower)
                .or_insert_with(|| {
                    format!(
                        "borrow {} before moving {}",
                        borrowed.place.expression(stages),
                        moved.place.expression(stages)
                    )
                });
        }
    }

    let mut ordered = Vec::new();
    while !before.is_empty() {
        let Some(next) = before
            .iter()
            .find_map(|(&index, required)| required.is_empty().then_some(index))
        else {
            return Err(cycle(stages, &before));
        };
        before.remove(&next);
        ordered.push(next);
        for required in before.values_mut() {
            required.remove(&next);
        }
    }
    Ok(ordered)
}

fn assemble(source: &str, input: &str, target: &str) -> Result<TokenStream, Box<dyn Error>> {
    let file = syn::parse_file(source)?;
    if !documentation_only(&file.attrs) || file.shebang.is_some() {
        return Err("expected a closed module of type and function declarations".into());
    }
    let mut declarations = BTreeMap::new();
    let mut functions = Vec::new();
    for item in file.items {
        match item {
            Item::Struct(declaration)
                if documentation_only(&declaration.attrs)
                    && declaration.generics.params.is_empty()
                    && declaration.generics.where_clause.is_none() =>
            {
                let name = declaration.ident.to_string();
                if declarations.insert(name.clone(), declaration).is_some() {
                    return Err(format!("duplicate type declaration {name}").into());
                }
            }
            Item::Fn(function) if function.sig.ident != "assemble_report" => {
                functions.push(function)
            }
            _ => return Err("unsupported declaration in the assembly module".into()),
        }
    }
    let input_type = declarations
        .get(input)
        .ok_or("input type is not declared here")?;
    let target_type = declarations
        .get(target)
        .ok_or("target type is not declared here")?;
    let Fields::Named(fields) = &input_type.fields else {
        return Err("the input must have named fields".into());
    };

    let mut providers = BTreeMap::from([(input.to_owned(), vec![Place::Input])]);
    for field in &fields.named {
        if !documentation_only(&field.attrs) {
            return Err("expected an unannotated input field".into());
        }
        let role = local_type(&field.ty, &declarations)?;
        let field = field.ident.clone().expect("named field");
        providers.entry(role).or_default().push(Place::Field(field));
    }

    let stages = functions
        .into_iter()
        .map(|function| stage(function, &declarations))
        .collect::<Result<Vec<_>, _>>()?;
    for (index, stage) in stages.iter().enumerate() {
        providers
            .entry(stage.output.clone())
            .or_default()
            .push(Place::Output(index));
    }
    let result = resolve(target, &providers, &stages)?;
    let mut calls = BTreeMap::new();
    let mut pending = vec![result.clone()];
    while let Some(place) = pending.pop() {
        let Place::Output(index) = place else {
            continue;
        };
        if calls.contains_key(&index) {
            continue;
        }
        let uses = stages[index]
            .inputs
            .iter()
            .map(|parameter| {
                Ok::<_, String>(Use {
                    place: resolve(&parameter.role, &providers, &stages)?,
                    access: parameter.access,
                })
            })
            .collect::<Result<Vec<_>, _>>()?;
        pending.extend(uses.iter().map(|argument| argument.place.clone()));
        calls.insert(index, uses);
    }

    let statements = order(&stages, &calls)?.into_iter().map(|index| {
        let name = &stages[index].name;
        let result = Place::Output(index).expression(&stages);
        let arguments = calls[&index].iter().map(|argument| {
            let expression = argument.place.expression(&stages);
            match argument.access {
                Access::Borrow => quote!(&#expression),
                Access::Move => expression,
            }
        });
        quote!(let #result = self::#name(#(#arguments),*);)
    });

    let input_name = &input_type.ident;
    let target_name = &target_type.ident;
    let result = result.expression(&stages);
    Ok(quote!(
        pub fn assemble_report(input: #input_name) -> #target_name {
            #(#statements)*
            #result
        }
    ))
}

fn main() -> Result<(), Box<dyn Error>> {
    let mut args = std::env::args_os().skip(1);
    let path = args.next().ok_or("expected the declaration file")?;
    let input = args.next().ok_or("expected the input type")?;
    let target = args.next().ok_or("expected the target type")?;
    let input = input.to_str().ok_or("invalid input type")?;
    let target = target.to_str().ok_or("invalid target type")?;
    let source = fs::read_to_string(path)?;
    println!("{}", assemble(&source, input, target)?);
    Ok(())
}
