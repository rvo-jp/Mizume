use super::{Catalog, Tool, call, delivery::RetainedPreflight, tools};
use crate::kernel::{Kernel, Outcome, failure};
use serde_json::Value;
use std::path::Path;

/// Owns the graph and verification state of one continuing agent connection.
pub(super) struct AgentSession {
    kernel: Kernel,
    catalog: Catalog,
    retained: Option<RetainedPreflight>,
}

impl AgentSession {
    pub(super) fn open(path: &Path, catalog: Catalog) -> Outcome<Self> {
        Ok(Self {
            kernel: Kernel::open_agent(path)?,
            catalog,
            retained: None,
        })
    }

    pub(super) fn snapshot_identity(&self) -> (u32, u32) {
        let graph = self.kernel.committed();
        (graph.revision, graph.next_id)
    }

    pub(super) fn tools(&self) -> &'static Value {
        tools(self.catalog)
    }

    pub(super) fn call(&mut self, name: &str, args: Value) -> Option<Outcome<Value>> {
        let tool = Tool::from_name(name)?;
        Some(call(
            tool,
            args,
            &mut self.kernel,
            Some(&mut self.retained),
            self.catalog,
        ))
    }
}

pub(crate) fn call_once(path: &Path, name: &str, args: Value) -> Outcome<Value> {
    if !args.is_object() {
        return Err(failure(
            "invalid_arguments",
            None,
            "expected an argument object",
        ));
    }
    let tool = Tool::from_name(name);
    if (tool == Some(Tool::Apply) && args.get("draft").is_some())
        || (tool == Some(Tool::Nodes) && args.get("draft") == Some(&Value::Bool(true)))
    {
        return Err(failure(
            "mcp_session_required",
            None,
            "held drafts are available only on a continuing MCP connection",
        ));
    }
    let mut kernel = Kernel::open(path)?;
    let tool = tool.ok_or_else(|| failure("unknown_tool", None, name))?;
    call(tool, args, &mut kernel, None, Catalog::default())
}
