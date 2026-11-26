"""Query a project language server for references, callers, renames or code actions."""

import argparse
from collections import deque
import json
from pathlib import Path
import queue
import subprocess
import threading
import time


def receive(stream, inbox):
    try:
        while True:
            headers = {}
            while True:
                line = stream.readline()
                if not line:
                    raise EOFError("language server closed its output")
                if not line.strip():
                    break
                name, value = line.decode("ascii").split(":", 1)
                headers[name.lower()] = value.strip()
            inbox.put(json.loads(stream.read(int(headers["content-length"]))))
    except (OSError, EOFError, ValueError, KeyError) as error:
        inbox.put(error)


def query(root, filename, server, method, line, character, new_name=None, timeout=60, minimum=0,
          open_files=(), reference_profile=None):
    uri = filename.as_uri()
    rust = filename.suffix == ".rs"
    commands = [server] if rust else [server, "--background-index", f"--compile-commands-dir={root}"]
    folders = [{"uri": root.as_uri(), "name": root.name}]
    started = time.monotonic()
    with subprocess.Popen(commands, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        inbox = queue.Queue()
        threading.Thread(target=receive, args=(proc.stdout, inbox), daemon=True).start()
        request_id = 0

        def send(message):
            data = json.dumps({"jsonrpc": "2.0", **message}).encode()
            proc.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
            proc.stdin.flush()

        def request(name, params):
            nonlocal request_id
            request_id += 1
            send({"id": request_id, "method": name, "params": params})
            while True:
                try:
                    msg = inbox.get(timeout=max(0, started + timeout - time.monotonic()))
                except queue.Empty:
                    raise TimeoutError(f"language server timed out during {name}") from None
                if isinstance(msg, Exception):
                    raise msg
                if "method" in msg and "id" in msg:
                    service = msg["method"]
                    if service == "workspace/configuration":
                        answer = [None] * len(msg["params"]["items"])
                    elif service == "workspace/workspaceFolders":
                        answer = folders
                    elif service in ("window/workDoneProgress/create", "client/registerCapability"):
                        answer = None
                    else:
                        send({"id": msg["id"], "error": {"code": -32601, "message": "Unsupported client method"}})
                        continue
                    send({"id": msg["id"], "result": answer})
                elif msg.get("id") == request_id:
                    return msg

        try:
            init = request("initialize", {"processId": None, "rootUri": root.as_uri(), "workspaceFolders": folders,
                "capabilities": {"general": {"positionEncodings": ["utf-16"]},
                                 "textDocument": {"callHierarchy": {"dynamicRegistration": False}},
                                 "workspace": {"workspaceFolders": True, "workspaceEdit": {"documentChanges": True}}}})
            if "error" in init:
                raise ValueError(init["error"])
            if init["result"]["capabilities"].get("positionEncoding", "utf-16") != "utf-16":
                raise ValueError("server selected an unsupported position encoding")
            send({"method": "initialized", "params": {}})
            # clangd indexes translation units; opening the caller also makes its header references available.
            primary = root / ("solution.rs" if rust else "solution.cpp")
            for path in dict.fromkeys([primary, *open_files, filename]):
                if path.is_file():
                    send({"method": "textDocument/didOpen", "params": {"textDocument": {
                        "uri": path.as_uri(), "languageId": "rust" if rust else "cpp",
                        "version": 1, "text": path.read_text()}}})
            pos = {"line": line, "character": character}
            params = {"textDocument": {"uri": uri}}
            if method == "codeAction":
                params.update(range={"start": pos, "end": pos}, context={"diagnostics": []})
            else:
                params["position"] = pos
                if method == "references":
                    params["context"] = {"includeDeclaration": True}
                elif method == "rename":
                    params["newName"] = new_name

            def ready_query(operation, arguments, min_results):
                name = operation if "/" in operation else f"textDocument/{operation}"
                while True:
                    response = request(name, arguments)
                    if "error" in response:
                        if response["error"]["code"] != -32801:
                            raise ValueError(response["error"])
                    else:
                        result = response.get("result")
                        if not min_results or (isinstance(result, list) and len(result) >= min_results):
                            return result
                    if time.monotonic() + .25 >= started + timeout:
                        raise TimeoutError(f"index was not ready for {operation}")
                    time.sleep(.25)

            if method == "rename" or (minimum and method != "references"):
                ready_query("references", {"textDocument": {"uri": uri}, "position": pos,
                                           "context": {"includeDeclaration": True}}, max(1, minimum))
            if method == "callHierarchy":
                if not init["result"]["capabilities"].get("callHierarchyProvider"):
                    raise ValueError("server does not advertise call hierarchy")
                result = callers(ready_query, params)
            else:
                result = ready_query(method, params, minimum if method == "references" else 0)
            if method == "references" and reference_profile is not None:
                reference_profile["start_and_index_seconds"] = time.monotonic() - started
                warm = []
                for _ in range(3):
                    from_ready = time.monotonic()
                    checked = ready_query(method, params, minimum)
                    warm.append(time.monotonic() - from_ready)
                    if sorted(checked, key=lambda value: json.dumps(value, sort_keys=True)) != sorted(
                            result, key=lambda value: json.dumps(value, sort_keys=True)):
                        raise ValueError("a warm query disagreed with the indexed references")
                reference_profile["warm_query_seconds"] = warm
            request("shutdown", None)
            send({"method": "exit"})
            return result
        finally:
            if proc.poll() is None:
                proc.terminate()


def callers(query, position):
    pending = deque(query("prepareCallHierarchy", position, 1))
    seen = set()
    observations = []
    while pending:
        item = pending.popleft()
        start = item["selectionRange"]["start"]
        key = (item["uri"], start["line"], start["character"])
        if key in seen:
            continue
        seen.add(key)
        incoming = query("callHierarchy/incomingCalls", {"item": item}, 0) or []
        observations.append({"item": item, "incoming": incoming})
        pending.extend(call["from"] for call in incoming)
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("method", choices=("references", "rename", "codeAction", "callHierarchy"))
    parser.add_argument("root", type=Path)
    parser.add_argument("file", type=Path, help="path relative to project root")
    parser.add_argument("line", type=int, help="zero-based line")
    parser.add_argument("character", type=int, help="zero-based UTF-16 column")
    parser.add_argument("--server", required=True)
    parser.add_argument("--new-name")
    parser.add_argument("--minimum-references", type=int, default=0, help="wait for indexing in a known fixture")
    args = parser.parse_args()
    if args.method == "rename" and not args.new_name:
        parser.error("rename requires --new-name")
    if min(args.minimum_references, args.line, args.character) < 0:
        parser.error("positions and reference counts must be nonnegative")
    root = args.root.resolve()
    print(json.dumps(query(root, (root / args.file).resolve(), args.server, args.method, args.line, args.character,
                           args.new_name, minimum=args.minimum_references)))


if __name__ == "__main__":
    main()
