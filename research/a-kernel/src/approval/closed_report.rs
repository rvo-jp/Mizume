use super::hex;
use sha2::{Digest, Sha256};
use syn::{Expr, Item, Lit, Type, Visibility};

const CALLER: &str = include_str!("../../fixtures/report/main.rs");
const PROVIDER: &str = include_str!("../../fixtures/report/policy.rs");
const REVIEWED_PROFILE: &str = "9bf9178cb0221aec0e3c0e2a9c0cab204cd0aa4dc06be43c15fcf9dda65249c2";

pub(super) fn provider(caller: &str, policy: &str) -> Option<&'static str> {
    if caller != CALLER {
        return None;
    }
    let extra = policy.strip_prefix(PROVIDER)?;
    // Updating the examples must not automatically extend the reviewed profile.
    let profile = Sha256::new()
        .chain_update(CALLER)
        .chain_update(b"\0")
        .chain_update(PROVIDER)
        .finalize();
    if hex(&profile) != REVIEWED_PROFILE {
        return None;
    }
    let file = syn::parse_file(extra).ok()?;
    // The pinned caller and provider have no references to this namespace or source inspection.
    // Literal private constants in that namespace cannot affect their name resolution.
    (file.shebang.is_none() && file.attrs.is_empty() && file.items.iter().all(is_note))
        .then_some(PROVIDER)
}

fn is_note(item: &Item) -> bool {
    let Item::Const(note) = item else {
        return false;
    };
    let Type::Reference(ty) = note.ty.as_ref() else {
        return false;
    };
    let Type::Path(element) = ty.elem.as_ref() else {
        return false;
    };
    let Expr::Lit(value) = note.expr.as_ref() else {
        return false;
    };
    note.attrs.is_empty()
        && matches!(note.vis, Visibility::Inherited)
        && note.ident.to_string().starts_with("_REPORT_NOTE_")
        && note.generics.params.is_empty()
        && note.generics.where_clause.is_none()
        && ty.lifetime.is_none()
        && ty.mutability.is_none()
        && element.qself.is_none()
        && element.path.is_ident("str")
        && value.attrs.is_empty()
        && matches!(value.lit, Lit::Str(_))
}
