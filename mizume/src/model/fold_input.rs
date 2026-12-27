use super::{BlockInput, FileInputRange, Id, LineInput, Node};

#[derive(Clone, Copy)]
pub(crate) enum FoldSource<'a> {
    Path {
        path: Id,
        stdin_max_bytes: Option<u32>,
    },
    Range(&'a FileInputRange),
}

impl<'a> FoldSource<'a> {
    pub(crate) const KEYS: [&'static str; 2] = ["path", "range"];
    pub(crate) const RANGE_BUDGET_CONFLICT: [&'static str; 2] = ["range", "stdin_max_bytes"];

    pub(crate) fn selected(node: &'a Node) -> Option<Self> {
        let Node::FoldFile {
            path,
            range,
            stdin_max_bytes,
            ..
        } = node
        else {
            return None;
        };
        match (path, range.as_ref(), stdin_max_bytes) {
            (Some(path), None, limit) => Some(Self::Path {
                path: *path,
                stdin_max_bytes: *limit,
            }),
            (None, Some(range), None) => Some(Self::Range(range)),
            _ => None,
        }
    }
}

#[derive(Clone, Copy)]
pub(crate) enum FoldInput<'a> {
    Byte(Id),
    Line(&'a LineInput),
    Block(&'a BlockInput),
}

impl<'a> FoldInput<'a> {
    pub(crate) const KEYS: [&'static str; 3] = ["byte", "line", "block"];

    pub(crate) fn selected(node: &'a Node) -> Option<Self> {
        let Node::FoldFile {
            byte, line, block, ..
        } = node
        else {
            return None;
        };
        match (byte, line.as_ref(), block.as_ref()) {
            (Some(byte), None, None) => Some(Self::Byte(*byte)),
            (None, Some(line), None) => Some(Self::Line(line)),
            (None, None, Some(block)) => Some(Self::Block(block)),
            _ => None,
        }
    }
}
