use crate::model::{Id, Type};
use serde::Serialize;

#[derive(Debug, Serialize)]
pub struct Diagnostic {
    pub code: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub node: Option<Id>,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mismatch: Option<TypeMismatch>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub edit: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub acceptance: Option<AcceptanceFailure>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fixture: Option<FixtureName>,
}

impl Diagnostic {
    pub fn new(
        code: &'static str,
        node: impl Into<Option<Id>>,
        message: impl Into<String>,
    ) -> Self {
        Self {
            code,
            node: node.into(),
            message: message.into(),
            mismatch: None,
            edit: None,
            acceptance: None,
            fixture: None,
        }
    }
}

#[derive(Debug, Serialize)]
pub struct FixtureName {
    pub field: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub index: Option<usize>,
    pub name_prefix: String,
    pub byte_length: usize,
}

#[derive(Debug, Serialize)]
pub struct TypeMismatch {
    pub expected: Type,
    pub actual: Type,
}

#[derive(Debug, Serialize)]
pub struct AcceptanceFailure {
    pub expected_exit_code: u8,
    pub actual: Execution,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub failed_files: Vec<String>,
}

#[derive(Clone, Copy, Debug, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum Execution {
    Exited { code: i32 },
    Terminated,
    TimedOut,
}
