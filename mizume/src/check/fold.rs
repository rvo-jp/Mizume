//! File folds may process a prefix before the rest of the input has been checked.
use crate::model::{Graph, Id, Node};
use std::collections::{BTreeMap, btree_map::Entry};

/// Return the first operation or recursive reference outside the total value subset.
pub(super) fn unsupported(graph: &Graph, root: Id) -> Option<Id> {
    let mut complete = BTreeMap::new();
    let mut pending = vec![(root, false)];
    while let Some((id, finish)) = pending.pop() {
        if finish {
            complete.insert(id, true);
            continue;
        }
        match complete.entry(id) {
            Entry::Occupied(entry) if !entry.get() => return Some(id),
            Entry::Occupied(_) => continue,
            Entry::Vacant(entry) => {
                entry.insert(false);
            }
        }
        let Some(node) = graph.nodes.get(&id) else {
            return Some(id);
        };
        match node {
            Node::Function { .. }
            | Node::Block { .. }
            | Node::Parameter { .. }
            | Node::Let { .. }
            | Node::Set { .. }
            | Node::Discard { .. }
            | Node::If { .. }
            | Node::IfValue { .. }
            | Node::IntegerDivision { .. }
            | Node::StoreElement { status: Some(_), .. }
            | Node::LoadElement { otherwise: Some(_), .. }
            | Node::ArrayLen { .. }
            | Node::ArrayBorrow { .. }
            | Node::ForRange { .. }
            | Node::Read { .. }
            | Node::Binary { .. }
            | Node::I32 { .. }
            | Node::I64 { .. }
            | Node::Bool { .. }
            | Node::Size { .. }
            | Node::SizeLowI32 { .. }
            | Node::SizeFromU32 { .. }
            | Node::I64FromSizeBits { .. }
            | Node::SizeFromI64Bits { .. }
            | Node::ByteViewLiteral { .. }
            | Node::ViewLen { .. }
            | Node::ViewSlice { .. }
            | Node::ViewByte { .. }
            | Node::ViewU32Le { .. }
            | Node::ViewWord { .. }
            | Node::ViewFind { .. }
            | Node::ViewFindWhere { .. }
            | Node::ViewTrimWhere { .. }
            | Node::FoldView { .. }
            | Node::ViewEqual { .. }
            | Node::ViewCompare { .. }
            | Node::LineIndexFlag { .. }
            | Node::I32Table { .. }
            | Node::Choose { .. }
            | Node::ChoiceIs { .. }
            | Node::ChoiceCode { .. }
            | Node::ChoiceFromCode { .. }
            | Node::SumValue { .. }
            | Node::MatchSum { .. }
            | Node::RecordValue { .. }
            | Node::RecordUpdate { .. }
            | Node::RecordGet { .. }
            | Node::ProjectRecord { .. }
            | Node::ReadBinaryRecord { .. }
            | Node::BinaryRecordWidth { .. }
            // A reachable Hole still prevents native generation.
            | Node::Hole { .. } => {}
            Node::Array { .. } if node.is_fixed_inline_array() => {}
            Node::Call { function, .. } => {
                pending.push((id, true));
                pending.push((*function, false));
                node.children(|node, _| pending.push((node, false)));
                continue;
            }
            _ => return Some(id),
        }
        pending.push((id, true));
        node.children(|node, _| pending.push((node, false)));
    }
    None
}
