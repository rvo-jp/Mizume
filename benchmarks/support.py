"""Shared transport and fixtures for Mizume's independent benchmarks."""
from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from benchmarks.native.native_format import LINUX

ROOT = Path(__file__).resolve().parents[1]

TEST_BINARY_ENV = "MIZUME_TEST_BINARY"


def regression_binary():
    default = ROOT / "target/release/mizume"
    return Path(os.environ.get(TEST_BINARY_ENV, default)).resolve()


def capture_process(command, cwd, timeout, *, data=None, env=None, encoding=None):
    """Capture a command; stop its process group when the caller's deadline expires."""
    started = time.perf_counter()
    with subprocess.Popen(
        command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env, encoding=encoding, errors="replace" if encoding else None, start_new_session=True,
    ) as proc:
        try:
            out, err = proc.communicate(data, timeout=timeout)
            return proc.returncode, out, err, time.perf_counter() - started
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                out, err = proc.communicate(timeout=2)
            except subprocess.TimeoutExpired as partial:
                # A process outside the killed group can still hold an inherited pipe.
                out, err = partial.stdout or b"", partial.stderr or b""
                if encoding:
                    out, err = (
                        stream.decode(encoding, errors="replace").replace("\r\n", "\n").replace("\r", "\n")
                        for stream in (out, err)
                    )
            return None, out, err, time.perf_counter() - started


def run(command, cwd, timeout, input_text=None):
    return capture_process(command, cwd, timeout, data=input_text, encoding="utf-8")


def build_rust_binary(root, name, *options, timeout=None):
    command = ["cargo", "build", "--release", "--bin", name,
               "--message-format=json-render-diagnostics", *options]
    code, output, error, _ = run(command, root, timeout)
    if code is None:
        raise ValueError(f"Cargo build for {name} timed out: {error[-1200:]}")
    messages = []
    executable = None
    for line in output.splitlines():
        event = json.loads(line)
        if event["reason"] == "compiler-message":
            message = event["message"].get("rendered")
            if message:
                messages.append(message)
        if event["reason"] == "compiler-artifact" and event.get("executable"):
            if event["target"]["name"] == name and "bin" in event["target"]["kind"]:
                executable = Path(event["executable"]).resolve()
    if code != 0:
        diagnostics = "".join([error, *messages]).strip()
        raise ValueError(f"Cargo build for {name} failed with status {code}: {diagnostics[-1200:]}")
    if executable is None or not executable.is_file():
        raise ValueError(f"Cargo did not report an executable for {name}")
    return executable


def observe_stop_before_eof(command, data, timeout=5):
    """Feed a short prefix and wait with the pipe open for a short diagnostic."""
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as process:
        try:
            process.stdin.write(data)
            process.stdin.flush()
            process.wait(timeout=timeout)
        finally:
            if process.poll() is None:
                process.kill()
            process.stdin.close()
            process.stdin = None
        stdout, stderr = process.communicate(timeout=timeout)
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def run_python_module(module, arguments, cwd, timeout):
    # Start the benchmark's own module while keeping the child in its trial directory.
    bootstrap = (
        "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
        "runpy.run_module(sys.argv.pop(1), run_name='__main__', alter_sys=True)"
    )
    return run([sys.executable, "-I", "-c", bootstrap, ROOT, module, *arguments], cwd, timeout)


class BuildError(ValueError):
    def __init__(self, message, codes):
        super().__init__(message)
        self.codes = sorted(set(codes))


def submit(binary, graph, requests):
    data = "".join(json.dumps(request) + "\n" for request in requests)
    code, output, _, _ = run([binary, "session", graph], graph.parent, 30, data)
    if code != 0:
        raise ValueError("Mizume session did not complete the evaluator operations")
    replies = [json.loads(line) for line in output.splitlines()]
    if len(replies) != len(requests):
        raise ValueError("Mizume session did not complete the evaluator operations")
    rejected = [reply for reply in replies if not reply.get("ok")]
    if rejected:
        raise BuildError(
            "Mizume rejected the evaluator operation",
            (diagnostic["code"] for reply in rejected for diagnostic in reply["diagnostics"]),
        )
    return [reply["result"] for reply in replies]


def inspect_solution(binary, source):
    if not source.is_file():
        raise ValueError("missing solution")
    snapshot, = submit(binary, source, [{"op": "inspect"}])
    functions = {}
    for node_id, node in snapshot["nodes"].items():
        if node["kind"] == "function":
            functions.setdefault((None, node["name"]), []).append(int(node_id))
        elif node["kind"] == "module":
            for member in node["functions"]:
                function = snapshot["nodes"][str(member)]
                functions.setdefault((node["name"], function["name"]), []).append(member)
    return snapshot, functions


class GraphEdits:
    def __init__(self, revision=0, next_id=1):
        self.requests = [{"op": "begin", "revision": revision}]
        self.next_id = next_id

    def node(self, kind, **fields):
        identifier = self.next_id
        self.next_id += 1
        self.requests.append({"op": "insert", "node": {"kind": kind, **fields}})
        return identifier

    def integer(self, value):
        return self.node("i32", value=value)

    def read(self, binding):
        return self.node("read", binding=binding)

    def binary(self, op, left, right):
        return self.node("binary", op=op, left=left, right=right)

    def parameters(self, names):
        return [self.node("parameter", name=name, ty="i32") for name in names]

    def function(self, name, params, result):
        return self.node("function", name=name, params=params, body=self.node("block", statements=[]),
                         returns="i32", result=result)

    def byte_fold(self, name, step, state_type="i32"):
        seed = self.node("parameter", name="seed", ty=state_type)
        data = self.node("parameter", name="data", ty="byte_view")
        state = self.node("let", name="state", ty=state_type, value=self.read(seed))
        offset = self.node("let", name="offset", ty="size", value=self.node("size", value=0))
        length = self.node("view_len", view=self.read(data))
        condition = self.binary("size_less_than", self.read(offset), length)
        byte = self.node("view_byte", view=self.read(data), index=self.read(offset))
        invocation = dict(kind="call", function=step, args=[self.read(state), byte])
        call_id = self.node(**invocation)
        update = self.node("set", binding=state, value=call_id)
        one = self.node("size", value=1)
        advance = self.node("set", binding=offset, value=self.binary("size_add", self.read(offset), one))
        repeat = self.node("while", condition=condition, body=self.node("block", statements=[update,advance]))
        function = self.node("function", name=name, params=[seed,data], returns=state_type,
                              body=self.node("block", statements=[state,offset,repeat]), result=self.read(state))
        return function, call_id, invocation, one

    def commit(self, binary, source):
        submit(binary, source, [*self.requests, {"op": "commit"}])


def compact(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def rpc_request(tool, args):
    return rpc_requests([(tool, args)])


def rpc_requests(calls):
    messages = [
        {"jsonrpc":"2.0", "id":1, "method":"initialize", "params":{"protocolVersion":"2025-06-18", "capabilities":{},
         "clientInfo":{"name":"transport-benchmark","version":"1"}}},
        {"jsonrpc":"2.0", "method":"notifications/initialized"},
    ]
    messages.extend({"jsonrpc":"2.0", "id":id, "method":"tools/call", "params":{"name":tool,"arguments":args}}
                    for id,(tool,args) in enumerate(calls,2))
    return "".join(compact(m) + "\n" for m in messages).encode()


def tool_body(result):
    if not isinstance(result, dict) or result.get("isError", False) is not False:
        raise ValueError("MCP tool failed")
    content = result.get("content", [])
    if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
            or content[0].get("type") != "text"):
        raise ValueError("expected one JSON text content")
    return json.loads(content[0]["text"])


def call(binary, source, tool, args):
    _, (reply,), (response,) = exchange(binary, source, [(tool, args)], timeout=30)
    return reply["result"], response


def exchange(binary, project, calls, *, timeout=35):
    request = rpc_requests(calls)
    code, output, error, seconds = run(
        [binary, "mcp", project], project.parent, timeout, request.decode(),
    )
    if code is None:
        raise ValueError(f"MCP exchange timed out after {timeout} seconds")
    events = [json.loads(line) for line in output.splitlines()]
    if code or [row.get("id") for row in events] != list(range(1, len(calls) + 2)):
        raise ValueError((error[-500:], events))
    results = []
    for row in events[1:]:
        content, = row["result"]["content"]
        results.append(json.loads(content["text"]))
    wire = dict(request_bytes=len(request), response_bytes=len(output.encode()), seconds=seconds)
    return wire, events[1:], results


def git(project, *args, check=True):
    # The calibration owns this temporary repo. Use reproducible commits and local tools.
    env = {**os.environ, "GIT_CONFIG_GLOBAL":os.devnull, "GIT_CONFIG_NOSYSTEM":"1",
           "GIT_AUTHOR_DATE":"2000-01-01T00:00:00Z", "GIT_COMMITTER_DATE":"2000-01-01T00:00:00Z"}
    return subprocess.run(["git", "-c", "user.name=Benchmark", "-c", "user.email=benchmark@example.invalid",
                           "-c", "core.hooksPath=/dev/null", *args], cwd=project, env=env, capture_output=True,
                          check=check, text=True, timeout=30)


def commit(project, message):
    git(project, "add", ".")
    git(project, "commit", "--quiet", "-m", message)
    return git(project, "rev-parse", "HEAD").stdout.strip()


def initialized_executable(binary, root):
    graph = root / "program.spg.json"
    initial = GraphEdits()
    function = initial.function("report", [], initial.integer(17))
    initial.requests.append(dict(op="set_entry", entry=function))
    initial.node("requirement", statement="Return the defined status", retained=True,
                 targets=[function], inputs=[], exit_code=17)
    initial.commit(binary, graph)
    return graph


def compile_probe(root, name, source):
    path = root / f"{name}.c"
    path.write_text(source)
    executable = root / name
    link = ["-ldl"] if LINUX else []
    subprocess.run(["clang", "-std=c17", path, *link, "-o", executable], cwd=root,
        check=True, capture_output=True, timeout=10)
    return dict(executable=str(executable), sha256=sha256(executable.read_bytes()).hexdigest())
