use crate::{
    agent::{self, Catalog},
    kernel::Kernel,
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Write},
    path::Path,
};

const VERSIONS: [&str; 4] = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];

#[derive(Clone, Copy, Eq, PartialEq)]
enum State {
    New,
    Initializing,
    Ready,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Initialize {
    protocol_version: String,
    capabilities: serde_json::Map<String, Value>,
    client_info: ClientInfo,
}

#[derive(Deserialize)]
struct ClientInfo {
    name: String,
    version: String,
}

#[derive(Deserialize)]
struct ToolCall {
    name: String,
    #[serde(default = "object")]
    arguments: Value,
}

fn object() -> Value {
    json!({})
}

pub(crate) fn session(
    path: &Path,
    catalog: Catalog,
    mut input: impl BufRead,
    mut output: impl Write,
) -> io::Result<bool> {
    let mut kernel = match Kernel::open_agent(path) {
        Ok(kernel) => kernel,
        Err(diagnostics) => {
            eprintln!("{}", json!({ "diagnostics":diagnostics }));
            return Ok(false);
        }
    };
    let mut state = State::New;
    let mut retained = None;
    let mut line = Vec::new();
    while input.read_until(b'\n', &mut line)? != 0 {
        if let Some(response) = process(&line, &mut state, &mut kernel, catalog, &mut retained) {
            serde_json::to_writer(&mut output, &response)?;
            writeln!(output)?;
            output.flush()?;
        }
        line.clear();
    }
    Ok(true)
}

fn process(
    line: &[u8],
    state: &mut State,
    kernel: &mut Kernel,
    catalog: Catalog,
    retained: &mut Option<agent::RetainedPreflight>,
) -> Option<Value> {
    let message: Value = match serde_json::from_slice(line) {
        Ok(message) => message,
        Err(_) => return Some(error(Value::Null, -32700, "Parse error")),
    };
    let id = message.get("id");
    let method = message.get("method").and_then(Value::as_str);
    if message.get("jsonrpc").and_then(Value::as_str) != Some("2.0")
        || method.is_none()
        || id.is_some_and(|id| !(id.is_string() || id.is_i64() || id.is_u64()))
    {
        return Some(error(Value::Null, -32600, "Invalid request"));
    }
    let method = method.expect("method was checked");
    let params = message.get("params");
    let Some(id) = id else {
        if method == "notifications/initialized" && *state == State::Initializing {
            *state = State::Ready;
        }
        return None;
    };
    let result = dispatch(method, params.cloned(), state, kernel, catalog, retained);
    Some(match result {
        Ok(result) => json!({"jsonrpc":"2.0","id":id,"result":result}),
        Err((code, message)) => error(id.clone(), code, message),
    })
}

type RpcError = (i32, &'static str);
const INVALID_PARAMS: RpcError = (-32602, "Invalid params");

fn dispatch(
    method: &str,
    params: Option<Value>,
    state: &mut State,
    kernel: &mut Kernel,
    catalog: Catalog,
    retained: &mut Option<agent::RetainedPreflight>,
) -> Result<Value, RpcError> {
    match method {
        "initialize" if *state == State::New => {
            let request: Initialize = serde_json::from_value(params.ok_or(INVALID_PARAMS)?)
                .map_err(|_| INVALID_PARAMS)?;
            if request.client_info.name.is_empty() || request.client_info.version.is_empty() {
                return Err(INVALID_PARAMS);
            }
            let _ = request.capabilities;
            *state = State::Initializing;
            let version = VERSIONS
                .iter()
                .copied()
                .find(|version| *version == request.protocol_version)
                .unwrap_or(VERSIONS[0]);
            Ok(json!({
                "protocolVersion":version,
                "serverInfo":{"name":env!("CARGO_PKG_NAME"),"version":env!("CARGO_PKG_VERSION")},
                "capabilities":{"tools":{}},
                "instructions":format!(
                    "The graph opened at revision {} with next_id {}. For a regression against retained examples in a tracked Git snapshot, use recover to find and verify a repair using local history. Use the current revision for other edits. After a commit use the returned revision. Use overview to locate unfamiliar definitions and verify to run saved examples. For targeted reads select names or subtrees.",
                    kernel.committed().revision, kernel.committed().next_id)
            }))
        }
        "initialize" => Err(INVALID_PARAMS),
        "ping" => Ok(object()),
        "server/discover" => Err((-32601, "Method not found")),
        _ if *state != State::Ready => Err((-32002, "Server not initialized")),
        "tools/list" => {
            if params
                .as_ref()
                .is_some_and(|params| !params.is_object() || params.get("cursor").is_some())
            {
                return Err(INVALID_PARAMS);
            }
            Ok(json!({"tools":agent::tools(catalog)}))
        }
        "tools/call" => {
            let request: ToolCall = serde_json::from_value(params.ok_or(INVALID_PARAMS)?)
                .map_err(|_| INVALID_PARAMS)?;
            if !request.arguments.is_object() {
                return Err(INVALID_PARAMS);
            }
            let result = agent::call(
                &request.name,
                request.arguments,
                kernel,
                Some(retained),
                catalog,
            )
            .ok_or(INVALID_PARAMS)?;
            let (body, is_error) = match result {
                Ok(result) => (result, false),
                Err(diagnostics) => (json!({"diagnostics":diagnostics}), true),
            };
            Ok(json!({"content":[{"type":"text","text":body.to_string()}],"isError":is_error}))
        }
        _ => Err((-32601, "Method not found")),
    }
}

fn error(id: Value, code: i32, message: &str) -> Value {
    json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":message}})
}
