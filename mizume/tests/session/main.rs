#[cfg(any(
    all(
        target_os = "macos",
        any(target_arch = "aarch64", target_arch = "x86_64")
    ),
    all(
        target_os = "linux",
        any(target_arch = "aarch64", target_arch = "x86_64"),
        target_env = "gnu"
    )
))]
mod delivery;
mod mcp;
#[cfg(any(
    all(
        target_os = "macos",
        any(target_arch = "aarch64", target_arch = "x86_64")
    ),
    all(
        target_os = "linux",
        any(target_arch = "aarch64", target_arch = "x86_64"),
        target_env = "gnu"
    )
))]
mod native;
mod refactoring;
mod review;
mod storage;

use serde_json::{Value, json};
use std::{
    io::{BufRead, BufReader, Write},
    path::Path,
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
};

fn git(root: &Path, args: &[&str]) -> String {
    let output = Command::new("git")
        .current_dir(root)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .args([
            "-c",
            "user.name=Mizume Test",
            "-c",
            "user.email=test@example.invalid",
        ])
        .args(args)
        .output()
        .unwrap();
    assert!(output.status.success(), "{output:?}");
    String::from_utf8(output.stdout).unwrap().trim().to_owned()
}

fn sha256(bytes: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    use std::fmt::Write;

    let mut hex = String::with_capacity(64);
    for byte in Sha256::digest(bytes) {
        write!(&mut hex, "{byte:02x}").unwrap();
    }
    hex
}

struct Session {
    child: Child,
    input: Option<ChildStdin>,
    output: BufReader<ChildStdout>,
}

impl Session {
    fn open(path: &Path) -> Self {
        Self::open_as("session", path)
    }

    fn open_as(command: &str, path: &Path) -> Self {
        Self::start(
            &mut Command::new(env!("CARGO_BIN_EXE_mizume")),
            &[command],
            path,
        )
    }

    fn start(process: &mut Command, arguments: &[&str], path: &Path) -> Self {
        let mut child = process
            .args(arguments)
            .arg(path)
            .current_dir(path.parent().unwrap())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let input = child.stdin.take();
        let output = BufReader::new(child.stdout.take().unwrap());
        Self {
            child,
            input,
            output,
        }
    }

    fn response(&mut self) -> Value {
        let mut line = String::new();
        assert_ne!(self.output.read_line(&mut line).unwrap(), 0);
        serde_json::from_str(&line).unwrap()
    }

    fn raw(&mut self, request: &[u8]) -> Value {
        self.send(request);
        self.response()
    }

    fn send(&mut self, request: &[u8]) {
        let input = self.input.as_mut().unwrap();
        input.write_all(request).unwrap();
        input.write_all(b"\n").unwrap();
    }

    fn ask(&mut self, request: Value) -> Value {
        self.raw(&serde_json::to_vec(&request).unwrap())
    }

    fn ok(&mut self, request: Value) -> Value {
        let response = self.ask(request);
        assert_eq!(response["ok"], true, "{response}");
        response["result"].clone()
    }

    fn insert(&mut self, node: Value) -> Value {
        self.ok(json!({"op":"insert","node":node}))["id"].clone()
    }

    fn close(mut self) {
        self.input.take();
        assert!(self.child.wait().unwrap().success());
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn diagnostic(response: &Value, code: &str) -> bool {
    response["diagnostics"]
        .as_array()
        .unwrap()
        .iter()
        .any(|d| d["code"] == code)
}

fn entry(session: &mut Session, body: Value, result: Value) -> Value {
    let main = session.insert(json!({
        "kind":"function","name":"entry","params":[],"body":body,"returns":"i32","result":result
    }));
    session.ok(json!({"op":"set_entry","entry":main}));
    main
}

fn empty_block(session: &mut Session) -> Value {
    session.insert(json!({"kind":"block","statements":[]}))
}

#[cfg(any(
    all(
        target_os = "macos",
        any(target_arch = "aarch64", target_arch = "x86_64")
    ),
    all(
        target_os = "linux",
        any(target_arch = "aarch64", target_arch = "x86_64"),
        target_env = "gnu"
    )
))]
fn native_process_guard() -> std::sync::MutexGuard<'static, ()> {
    // Exercise the real two-second timeout without contention from other
    // tests launching and validating fresh native executables.
    static NATIVE: std::sync::Mutex<()> = std::sync::Mutex::new(());
    NATIVE
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

#[cfg(any(
    all(
        target_os = "macos",
        any(target_arch = "aarch64", target_arch = "x86_64")
    ),
    all(
        target_os = "linux",
        any(target_arch = "aarch64", target_arch = "x86_64"),
        target_env = "gnu"
    )
))]
fn replay(session: &mut Session, requests: &str) -> Vec<Value> {
    requests
        .lines()
        .map(|line| session.raw(line.as_bytes()))
        .collect()
}

#[cfg(any(
    all(
        target_os = "macos",
        any(target_arch = "aarch64", target_arch = "x86_64")
    ),
    all(
        target_os = "linux",
        any(target_arch = "aarch64", target_arch = "x86_64"),
        target_env = "gnu"
    )
))]
fn failure_codes(responses: &[Value]) -> Vec<&str> {
    responses
        .iter()
        .filter(|response| response["ok"] == false)
        .flat_map(|response| response["diagnostics"].as_array().unwrap())
        .map(|diagnostic| diagnostic["code"].as_str().unwrap())
        .collect()
}

fn rpc(session: &mut Session, method: &str, params: Value) -> Value {
    session.ask(json!({"jsonrpc":"2.0","id":"request","method":method,"params":params}))
}

fn tool(session: &mut Session, name: &str, args: Value) -> (bool, Value) {
    let response = rpc(session, "tools/call", json!({"name":name,"arguments":args}));
    assert_eq!(response["id"], "request");
    let result = &response["result"];
    let error = result["isError"].as_bool().expect("tool result");
    let body = serde_json::from_str(result["content"][0]["text"].as_str().unwrap()).unwrap();
    (error, body)
}

fn initialize(session: &mut Session, version: &str) -> Value {
    let response = rpc(
        session,
        "initialize",
        json!({
            "protocolVersion":version, "capabilities":{}, "clientInfo":{"name":"mizume-test","version":"1"}
        }),
    );
    session.send(br#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#);
    response
}

fn insert(node: Value) -> Value {
    json!({"op":"insert","node":node})
}
