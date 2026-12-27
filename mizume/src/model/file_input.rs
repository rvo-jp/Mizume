use super::{FileInputSection, Id, Node, RelativeFileRead};

// Keep the persisted optional fields, but share their interpretation with the agent schema.
macro_rules! file_input_sources {
    ($($field:ident => $source:ident($value:ty)),+ $(,)?) => {
        #[derive(Clone, Copy)]
        pub(crate) enum FileInputSource<'a> {
            $($source(&'a $value)),+
        }

        impl<'a> FileInputSource<'a> {
            pub(crate) const KEYS: &'static [&'static str] = &[$(stringify!($field)),+];

            pub(crate) fn supplied(node: &'a Node) -> impl Iterator<Item = Self> {
                let sources = match node {
                    Node::WithFileInput { $($field),+, .. } => {
                        [$($field.as_ref().map(|value| Self::$source(value))),+]
                    }
                    _ => [None; Self::KEYS.len()],
                };
                sources.into_iter().flatten()
            }
        }
    };
}

file_input_sources! {
    path => Named(Id),
    relative => Relative(RelativeFileRead),
    artifact => Artifact(Id),
    view => View(Id),
    section => Section(FileInputSection),
}

impl<'a> FileInputSource<'a> {
    pub(crate) fn selected(node: &'a Node) -> Option<Self> {
        let mut supplied = Self::supplied(node);
        let source = supplied.next()?;
        supplied.next().is_none().then_some(source)
    }
}
