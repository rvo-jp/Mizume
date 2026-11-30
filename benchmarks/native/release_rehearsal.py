"""Check an already built release binary against the public CLI and MCP examples."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from subprocess import TimeoutExpired
import sys
from tempfile import TemporaryDirectory

from benchmarks.native.portable_artifacts import artifact_architecture, execute
from benchmarks.support import ROOT, rpc_requests, submit

LEGACY_SNAPSHOTS = (
    "hex-handoff-504aeb6d.spg.json",
    "rle-bulk-c8ebeb30.spg.json",
    "rle-handoff-cffcfd5f.spg.json",
)
DEMO = (
    ("create", "demo-v1", 30, [["type_mismatch"], ["unfilled_hole"]]),
    ("update", "demo-v2", 56, [["wrong_replacement_kind"], ["invalid_target", "missing_child"]]),
)


def check_mcp(binary, project, expected_version):
    raw, = execute(binary, "mcp", project, cwd=project.parent,
                   data=rpc_requests([])).splitlines()
    response = json.loads(raw)
    info = response["result"]["serverInfo"]
    if response["id"] != 1 or info != {"name": "mizume", "version": expected_version}:
        raise ValueError(("unexpected MCP initialization", response))
    return info


def check_demo(binary, project, architecture):
    results = {}
    for name, product, status, expected_errors in DEMO:
        commands = (ROOT / "examples" / f"{name}.jsonl").read_bytes()
        output = execute(binary, "session", project, cwd=project.parent, data=commands)
        replies = [json.loads(line) for line in output.splitlines()]
        errors = [sorted(diagnostic["code"] for diagnostic in reply["diagnostics"])
                  for reply in replies if not reply["ok"]]
        if len(replies) != len(commands.splitlines()) or errors != expected_errors:
            raise ValueError(("unexpected demo diagnostics", name, errors))
        executable = project.parent / product
        artifact_architecture(executable, architecture)
        execute(executable, cwd=project.parent, expected=status)
        results[name] = {"exit": status, "intentional_diagnostics": errors}
    return results


def check_quick_start(binary, root, architecture):
    root.mkdir()
    graph = root / "aggregate.spg.json"
    commands = (ROOT / "examples" / "tsv.jsonl").read_bytes()
    output = execute(binary, "session", graph, cwd=root, data=commands)
    replies = [json.loads(line) for line in output.splitlines()]
    if len(replies) != len(commands.splitlines()) or any(not reply["ok"] for reply in replies):
        raise ValueError("README TSV session did not complete")
    executable = root / "aggregate"
    artifact_architecture(executable, architecture)
    (root / "input.tsv").write_bytes(b"A\t4\nB\t5\nA\t3\n")
    execute(executable, "input.tsv", "output.tsv", cwd=root)
    actual = (root / "output.tsv").read_bytes()
    if actual != b"A\t7\nB\t5\nC\t0\nD\t0\n":
        raise ValueError(("unexpected README TSV output", actual))
    return actual.decode("ascii")


def check_legacy(binary, root):
    results = {}
    for name in LEGACY_SNAPSHOTS:
        saved = (ROOT / "benchmarks" / "fixtures" / name).read_bytes()
        copied = root / name
        copied.write_bytes(saved)
        actual, = submit(binary, copied, [{"op": "inspect"}])
        if actual != json.loads(saved) or copied.read_bytes() != saved:
            raise ValueError(("legacy snapshot changed on opening", name))
        results[name] = {"format": actual["format"], "revision": actual["revision"],
                         "file_sha256": sha256(saved).hexdigest()}
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("version", help="Expected version from the candidate's Cargo.toml.")
    args = parser.parse_args()
    binary = args.binary.resolve()
    architecture = artifact_architecture(binary)
    with TemporaryDirectory(prefix="mizume-release-rehearsal-") as temporary:
        root = Path(temporary)
        project = root / "project.spg.json"
        version = execute(binary, "--version", cwd=root).decode().strip()
        if version != f"mizume {args.version}":
            raise ValueError(("unexpected CLI version", version))
        result = {
            "target": f"{sys.platform} {architecture}",
            "binary_sha256": sha256(binary.read_bytes()).hexdigest(),
            "cli_version": version,
            "mcp_server_info": check_mcp(binary, project, args.version),
            "demo": check_demo(binary, project, architecture),
            "legacy_snapshots": check_legacy(binary, root),
            "readme_tsv_output": check_quick_start(binary, root / "tsv", architecture),
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except TimeoutExpired as error:
        report = {
            "status": "rehearsal_timed_out",
            "command": [str(part) for part in error.cmd],
            "limit_seconds": error.timeout,
        }
        if error.cmd[1:2] == ["session"]:
            output = error.stdout or b""
            report["complete_reply_lines"] = output.count(b"\n")
        print(json.dumps(report), file=sys.stderr)
        sys.exit(1)
