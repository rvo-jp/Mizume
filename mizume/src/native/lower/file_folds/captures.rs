use crate::{
    model::{Graph, Id, LineCapture, Node},
    native::lower::{Function, llvm_type},
};
use std::{borrow::Cow, fmt::Write};

pub(super) struct Captures(Vec<CapturedValue>);

struct CapturedValue {
    local: Id,
    source: Id,
    ty: Cow<'static, str>,
}

impl Captures {
    pub(super) fn new(graph: &Graph, captures: &[LineCapture]) -> Self {
        Self(
            captures
                .iter()
                .map(|capture| {
                    let Node::Parameter { ty, .. } = graph.nodes[&capture.binding] else {
                        unreachable!("line captures were checked");
                    };
                    CapturedValue {
                        local: capture.binding,
                        source: capture.from,
                        ty: llvm_type(ty),
                    }
                })
                .collect(),
        )
    }

    pub(super) fn len(&self) -> usize {
        self.0.len()
    }

    pub(super) fn types(&self) -> impl Iterator<Item = &str> {
        self.0.iter().map(|value| value.ty.as_ref())
    }

    pub(super) fn parameters(&self) -> String {
        let mut parameters = String::new();
        for value in &self.0 {
            write!(parameters, ", {} %param_{}", value.ty, value.local).unwrap();
        }
        parameters
    }

    pub(super) fn store(&self, code: &mut Function<'_>, storage: &str, fold: Id) {
        for (index, CapturedValue { local, source, ty }) in self.0.iter().enumerate() {
            let value = code.bound_value(*source, format_args!("captured_{local}"));
            let field = index + 1;
            writeln!(
                code.body,
                "  %capture_address_{local} = getelementptr inbounds {storage}, ptr %fold_state_{fold}, i32 0, i32 {field}\n  store {ty} {value}, ptr %capture_address_{local}"
            )
            .unwrap();
        }
    }

    pub(super) fn load(&self, storage: &str, state: &str, body: &mut String) {
        for (index, CapturedValue { local, ty, .. }) in self.0.iter().enumerate() {
            let field = index + 1;
            writeln!(
                body,
                "  %capture_address_{local} = getelementptr inbounds {storage}, ptr {state}, i32 0, i32 {field}\n  %param_{local} = load {ty}, ptr %capture_address_{local}"
            )
            .unwrap();
        }
    }
}
