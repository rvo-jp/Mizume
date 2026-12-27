//! Public C declarations and their resolved argument order.
use super::{
    CAbiType, CArgument, CArgumentLayout, CLengthEncoding, CResourceBorrow, CSignatureRef, Graph,
    Id, Node,
};

#[derive(Clone, Copy)]
pub(crate) enum COperand {
    Value { parameter: usize, ty: CAbiType },
    Address { parameter: usize, ty: CAbiType },
    SizeLength { parameter: usize },
    SignedLength { parameter: usize },
    CountAddress { parameter: usize },
    Resource,
}

impl COperand {
    fn resolve(
        part: CArgument,
        parameter_type: impl FnOnce(usize) -> CAbiType,
        counted: impl FnOnce(usize) -> bool,
    ) -> Self {
        match part {
            CArgument::Value { parameter } => Self::Value {
                parameter,
                ty: parameter_type(parameter),
            },
            CArgument::Address { parameter } => Self::Address {
                parameter,
                ty: parameter_type(parameter),
            },
            CArgument::Length {
                parameter,
                encoding: CLengthEncoding::I32,
            } => Self::SignedLength { parameter },
            CArgument::Length {
                parameter,
                encoding: CLengthEncoding::Size,
            } if counted(parameter) => Self::CountAddress { parameter },
            CArgument::Length {
                parameter,
                encoding: CLengthEncoding::Size,
            } => Self::SizeLength { parameter },
            CArgument::Resource => Self::Resource,
        }
    }
}

pub(crate) struct COperands(Vec<COperand>);

impl COperands {
    pub(crate) fn iter(&self) -> impl Iterator<Item = COperand> + '_ {
        self.0.iter().copied()
    }

    pub(crate) fn counts_length(&self, parameter: usize) -> bool {
        self.iter().any(|operand| {
            matches!(operand, COperand::CountAddress { parameter: counted } if counted == parameter)
        })
    }
}

impl CSignatureRef<'_> {
    pub(crate) fn export_operands(self) -> COperands {
        self.resolve_operands(&self.public_arguments())
    }

    pub(crate) fn import_operands(
        self,
        borrow: Option<CResourceBorrow>,
        layout: Option<&CArgumentLayout>,
    ) -> COperands {
        self.resolve_operands(&self.c_arguments(borrow, layout.map(|layout| &*layout.arguments)))
    }

    fn resolve_operands(self, parts: &[CArgument]) -> COperands {
        COperands(
            parts
                .iter()
                .map(|&part| {
                    COperand::resolve(
                        part,
                        |parameter| self.params().nth(parameter).expect("validated C argument"),
                        |parameter| self.passes_length_by_reference(parameter),
                    )
                })
                .collect(),
        )
    }
}

pub(crate) fn acquisition_operands(
    params: &[CAbiType],
    resource_position: Option<usize>,
) -> impl Iterator<Item = COperand> + '_ {
    CArgument::natural(params.iter().copied(), resource_position)
        .into_iter()
        .map(|part| COperand::resolve(part, |parameter| params[parameter], |_| false))
}

pub(crate) const C_SYMBOL_PATTERN: &str = "^[A-Za-z_][A-Za-z0-9_]*$";

pub(crate) fn valid_symbol(symbol: &str) -> bool {
    let mut bytes = symbol.bytes();
    bytes
        .next()
        .is_some_and(|b| b.is_ascii_alphabetic() || b == b'_')
        && bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

pub(crate) fn exports(graph: &Graph) -> impl Iterator<Item = (Id, &str, Id, CSignatureRef<'_>)> {
    graph.nodes.iter().filter_map(|(&id, node)| {
        let (symbol, function, signature) = c_export(node)?;
        Some((id, symbol, function, signature))
    })
}

pub(crate) fn c_export(node: &Node) -> Option<(&str, Id, CSignatureRef<'_>)> {
    let Node::CExport {
        symbol,
        function,
        arity,
        signature,
        result,
        layout,
    } = node
    else {
        return None;
    };
    Some((
        symbol,
        *function,
        CSignatureRef::declared(*arity, signature.as_ref(), result.as_ref(), layout.as_ref())?,
    ))
}
