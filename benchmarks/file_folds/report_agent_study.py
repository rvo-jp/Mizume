"""Live calibration of report construction over a common prepared CSV lexer."""

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import itertools
import json
from pathlib import Path
import platform
from random import Random
import subprocess
import sys
from tempfile import TemporaryDirectory

from benchmarks.agents.compare import MCP_SERVER, codex_metrics
from benchmarks.support import ROOT, call, run
from benchmarks.files.csv_records.records import BEGIN, END, PHYSICAL_BLANK, QUOTED_LF, grammar, scan

from .report_definition import Observation, assemble
from .report_definition_cases import LIMIT, WINDOW, csv_machine, sample_csv
from .report_recipe import wire_size


OBSERVATION = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string"},
        "kind": {"type": "string", "enum": ["count", "start", "end"]},
        "event": {"type": "string", "enum": ["row_begin", "row_end", "quoted_lf"]},
        "start": {"type": "string", "enum": ["row_begin"]},
        "skip_first": {"type": "boolean"},
    },
    "required": ["name", "kind", "event"],
}
TOOL = {
    "name": "construct_report",
    "description": (
        "Build a native report over the prepared quote-aware CSV lexer. It emits row_begin at the "
        "opening byte, row_end immediately after the closing byte or at EOF, and quoted_lf "
        "for each LF inside quoted fields. List integer observations in output order. "
        "count adds the chosen event, start records the last paired opening at the specified "
        "closing event and needs start, end records the last closing boundary. "
        "skip_first skips the first occurrence of the selected event for this observation. "
        "Start/end with no matching completion produce -1. The tool derives the single bounded "
        "read, validity guard, writer and native artifact. Supply four integers expected on "
        "the fixture with bytes A,B LF 1,2 LF. Input and output are positional paths."
    ),
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "observations": {"type": "array", "minItems": 4, "maxItems": 4, "items": OBSERVATION},
            "fixture_report": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "integer"}},
        },
        "required": ["observations", "fixture_report"],
    },
}
PROMPT = """Build a native command-line program with two positional paths, input CSV and output report.
Use the prepared quote-aware CSV lexer provided for your language, or another solution with the same behavior.
Records end on LF or CRLF outside quoted fields, and a final record can end at EOF. A quote opens only
at the beginning of a field and doubled quotes inside a quoted field represent a literal quote.
Bare CR outside quotes, unterminated quotes and characters after a closing quote other than comma,
newline or a doubled quote are invalid. Keep physical empty records. The first logical record is the header.

On valid CSV, write four decimal integers, each followed by LF, in this order:
1. number of logical records after the header;
2. number of LF bytes inside quoted fields, including the header;
3. zero-based byte offset of the start of the last data record, or -1 if absent;
4. exclusive byte offset of the end of that data record (after its line ending if present), or -1 if absent.

Return 0 on success and 65 on invalid input or a file above 128 MiB. Existing output must survive these
rejections. Read in chunks no larger than 4 MiB. Return 64 on incorrect argument count and 74 on I/O
failure. Empty input is a valid file with no header and no data. The evaluator builds and independently
tests your program. The fixture "A,B\n1,2\n" has one header and one data record.
"""


def read_declaration(arguments):
    metrics = tuple(Observation(**item) for item in arguments["observations"])
    expected = arguments["fixture_report"]
    if (len(metrics) != 4 or len({item.name for item in metrics}) != 4 or len(expected) != 4
            or any(type(value) is not int for value in expected)
            or any(not item.name or item.name == "accepted" for item in metrics)):
        raise ValueError("use four distinct output observations and four fixture results")
    if any(item.event not in ("row_begin", "row_end", "quoted_lf")
           or item.kind == "start" and item.start != "row_begin"
           or item.kind not in ("start", "end", "count")
           or item.start not in ("", "row_begin")
           or item.after or item.on_failure != -1
           or type(item.skip_first) is not bool for item in metrics):
        raise ValueError("choose the listed CSV events and a valid observation")
    return metrics, expected


def constructed(binary, root, arguments, *, receipt=None):
    publication = root / "published"
    if publication.exists():
        raise ValueError("the report has already been verified and published")
    metrics, expected = read_declaration(arguments)
    with TemporaryDirectory(prefix="candidate-", dir=root) as scratch:
        path = Path(scratch) / "publication"
        path.mkdir()
        result, columns, _, edits = assemble(binary, path / "report.spg.json", csv_machine(),
            (Observation("accepted", "valid"), *metrics), consume_invalid=False,
            error_at_offender=False, capacity=WINDOW, limit=LIMIT, example=(b"A,B\n1,2\n", expected))
        reply, content = call(binary, path / "report.spg.json", "deliver", dict(
            revision=1, edits=[], output="report", fold_parallel_lanes=4))
        if reply["isError"]:
            raise ValueError(str(content)[:1200])
        info = dict(artifact="published/report", function=result, fields=columns, expanded_edits=edits,
                    declared_bytes=wire_size(arguments), artifact_sha256=sha256((path / "report").read_bytes()).hexdigest())
        response = dict(artifact=info["artifact"], verified_examples=1)
        if receipt is not None:
            with TemporaryDirectory(prefix="checked-file-", dir=root) as temporary:
                observed = evaluate(path / "report", Path(temporary), 24)
            if observed["status"] != "pass":
                raise ValueError("the independent public file checks rejected the candidate")
            info["public_verification"] = observed
            if receipt == "evidence":
                response["verified_file_cases"] = observed["passed"]
                response["verified_conditions"] = ["input limit", "I/O failure", "invalid arguments"]
                response["artifact_sha256"] = info["artifact_sha256"]
        (path / "submitted.json").write_text(json.dumps({"request": arguments, **info}) + "\n")
        path.rename(publication)
    return response


def serve(tool, invoke):
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        response = {"jsonrpc": "2.0", "id": request["id"]}
        params = request.get("params", {})
        method = request["method"]
        if method == "initialize":
            response["result"] = {"protocolVersion": params["protocolVersion"],
                "serverInfo": {"name": "mizume-finite-report-study", "version": "1"},
                "capabilities": {"tools": {}}}
        elif method == "ping":
            response["result"] = {}
        elif method == "tools/list":
            response["result"] = {"tools": [tool]}
        elif method == "tools/call" and params["name"] == tool["name"]:
            try:
                value, failed = invoke(params["arguments"]), False
            except (AssertionError, KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
                value, failed = {"error": str(error)[:1440]}, True
            response["result"] = {"content": [{"type": "text", "text": json.dumps(value)}],
                                  "isError": failed}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(response, separators=(",", ":")), flush=True)


def prepare_lexer(root, arm, *, blank_events=False):
    def event_bits(bits):
        blank = END | PHYSICAL_BLANK
        return (bits & 7) | (8 if blank_events and bits & blank == blank else 0)

    model = grammar(True)
    radix = 16 if blank_events else 8
    rows = [[int(to) * radix + event_bits(bits) for to, bits in row] for row in model.transitions]
    endings = [-1 if item is None else event_bits(item) for item in model.final]
    values = ",\n".join(", ".join(map(str, row)) for row in rows)
    finish = ", ".join(map(str, endings))
    if arm == "rust":
        functions = '''pub const BEGIN: u16 = 1;
pub const END: u16 = 2;
pub const QUOTED_LF: u16 = 4;

#[derive(Default)]
pub struct Lexer {
    mode: usize,
}

impl Lexer {
    pub fn next(&mut self, byte: u8) -> u16 {
        let cell = TABLE[self.mode * 256 + byte as usize];
        self.mode = (cell >> 3) as usize;
        cell & 7
    }

    pub fn finish(&self) -> Option<u16> {
        u16::try_from(ENDINGS[self.mode]).ok()
    }
}
'''
        if blank_events:
            functions = functions.replace("cell >> 3", "cell >> 4").replace("cell & 7", "cell & 15")
            functions += "\npub const BLANK_END: u16 = 8;\n"
        (root / "lexer.rs").write_text(functions + f"\nconst TABLE: [u16; 2048] = [{values}];\n"
            f"const ENDINGS: [i16; 8] = [{finish}];\n")
    else:
        functions = '''#pragma once
#include <cstdint>
#include <optional>

struct Lexer {
  static constexpr std::uint16_t BEGIN = 1, END = 2, QUOTED_LF = 4;
  std::uint16_t next(std::uint8_t byte) {
    const auto cell = TABLE[mode * 256 + byte];
    mode = cell >> 3;
    return cell & 7;
  }
  std::optional<std::uint16_t> finish() const {
    return ENDINGS[mode] < 0 ? std::nullopt : std::optional<std::uint16_t>(ENDINGS[mode]);
  }
private:
  unsigned mode = 0;
'''
        if blank_events:
            functions = functions.replace("cell >> 3", "cell >> 4").replace("cell & 7", "cell & 15")
            functions = functions.replace("QUOTED_LF = 4;", "QUOTED_LF = 4, BLANK_END = 8;")
        (root / "lexer.h").write_text(functions + f"  static constexpr std::uint16_t TABLE[2048] = {{{values}}};\n"
            f"  static constexpr std::int16_t ENDINGS[8] = {{{finish}}};\n}};\n")


def codex_trial(args, workspace, prompt, tool=None, server_args=(), module=None, *, server_name=MCP_SERVER):
    command = [args.codex, "exec", "--ignore-user-config", "--json", "--skip-git-repo-check",
               "--sandbox", "workspace-write", "--ephemeral", "-C", workspace, "--model", args.model]
    if getattr(args, "disable_shell_tool", False):
        command += ["--disable", "shell_tool"]
    if tool:
        server = f"mcp_servers.{server_name}"
        bootstrap = (
            "import runpy,sys; sys.path.insert(0,sys.argv.pop(1));"
            "runpy.run_module(sys.argv.pop(1),run_name='__main__',alter_sys=True)"
        )
        address = [sys.executable, "-I", "-c", bootstrap, str(ROOT), module, *map(str, server_args)]
        command += ["-c", f"{server}.command=" + json.dumps(address[0]),
                    "-c", f"{server}.args=" + json.dumps(address[1:]),
                    "-c", f"{server}.required=true",
                    "-c", f'{server}.tools.{tool}.approval_mode="approve"']
    outcome = run(command + [prompt], workspace, args.seconds)
    measurements = codex_metrics(outcome, args.token_budget, observe_commands=True)
    activity = Counter()
    mcp_activity = Counter()
    for line in outcome[1].splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "item.completed" and isinstance(event.get("item"), dict):
            item = event["item"]
            kind = item.get("type", "unknown")
            activity[kind] += 1
            if kind == "mcp_tool_call":
                mcp_activity[f"{item.get('server')}/{item.get('tool')}"] += 1
    measurements["activity"] = dict(activity)
    measurements["mcp_activity"] = dict(mcp_activity)
    return measurements


def launch(args, arm, workspace, receipt=None):
    tool = None
    server_args = []
    if arm == "mizume":
        tool = "construct_report"
        server_args = ["--serve", args.mizume, workspace]
        if receipt:
            server_args.extend(("--receipt", receipt))
        handoff = (f"Use the configured Mizume {tool} MCP tool. Supply observation declarations. "
                   "Complete the native artifact through this tool.")
    else:
        prepare_lexer(workspace, arm)
        handoff = ("Use local workspace tools. Submit solution.rs using Rust" if arm == "rust"
                   else "Use local workspace tools. Submit solution.cpp using C++20")
        file = "lexer.rs" if arm == "rust" else "lexer.h"
        handoff += (f". The optional prepared lexer is {file}. Use Lexer::default() in Rust or "
                    "Lexer{} in C++. Its next(byte) returns a mask, 1=row_begin, 2=row_end, "
                    "4=quoted_lf. Its finish() returns a mask of trailing events, or none for invalid input. "
                    "In Rust the constants are in the lexer module. In C++ they are in Lexer. "
                    "The table contents are implementation detail and need not be read.")
    measurements = codex_trial(args, workspace, PROMPT + "\n" + handoff,
                               tool, server_args, __spec__.name)
    submitted = workspace / "published" / "submitted.json"
    if submitted.is_file():
        measurements["construction"] = json.loads(submitted.read_text())
    return measurements


def reference(data):
    model = grammar(True)
    scanned = scan(model, data, (0, len(data)))
    if scanned is None:
        return 65, b"keep"
    rows, (start, end) = scanned
    mode, quoted = model.initial, 0
    for item in data:
        mode, bits = model.transitions[mode][item]
        quoted += int(bool(bits & QUOTED_LF))
    result = (max(rows - 1, 0), quoted, start if rows > 1 else -1, end if rows > 1 else -1)
    return 0, "".join(f"{value}\n" for value in result).encode()


def compile_control(work, arm, executable, flags=()):
    if arm == "rust":
        command = ["rustc", "--edition=2024", "-C", "opt-level=3", *flags,
                   "-o", executable, "solution.rs"]
    else:
        command = ["clang++", "-std=c++20", "-O3", *flags, "-o", executable, "solution.cpp"]
    status, _, stderr, _ = run(command, work, 40)
    if status != 0:
        return dict(status="build_failed", diagnostics=stderr[:1000])
    return None


def grade(work, arm, count):
    executable = work / ("published/report" if arm == "mizume" else "report")
    if arm != "mizume":
        failed = compile_control(work, arm, executable)
        if failed:
            return failed
    if not executable.is_file():
        return dict(status="missing_artifact")
    if arm == "mizume":
        submission = work / "published" / "submitted.json"
        if not submission.is_file() or json.loads(submission.read_text()).get("artifact_sha256") != sha256(
            executable.read_bytes()).hexdigest():
            return dict(status="artifact_changed_after_verification")
    return evaluate(executable, work, count)


def evaluate(executable, work, count, *, oracle=reference, extra=()):
    src, dst = work / "input", work / "output"
    fixtures = [b"", b"a\n1\n", b"a\r\n\r\n\n", b'a,"b\nc"\n1,"hello\r\nworld"\r\n2,x',
                b'a\n"', b'a\n2\ra', b',"a"x\n', b'a,"\x00"\r\n1,\x00\r\n']
    gen = itertools.islice(sample_csv(), count) if count is not None else sample_csv()
    failed, passed, differences = [], 0, 0
    for data in itertools.chain(fixtures, extra, gen):
        src.write_bytes(data)
        dst.write_bytes(b"keep")
        expected = oracle(data)
        status, _, _, _ = run([executable, src, dst], work, 10)
        with dst.open("rb") as file:
            actual = status, file.read(100)
        if actual == expected:
            passed += 1
        else:
            differences += 1
        if actual != expected and len(failed) < 8:
            failed.append(dict(prefix=data[:40].hex(), size=len(data), expected=expected[0], result=status,
                               expected_report=expected[1].hex(), returned_report=actual[1].hex()))
    with src.open("wb") as file:
        file.truncate(LIMIT + 1)
    dst.write_bytes(b"keep")
    oversized, _, _, _ = run([executable, src, dst], work, 10)
    respects_limit = oversized == 65 and dst.read_bytes() == b"keep"
    dst.write_bytes(b"keep")
    missing, _, _, _ = run([executable, work / "absent", dst], work, 10)
    io_status = missing == 74 and dst.read_bytes() == b"keep"
    usage, _, _, _ = run([executable], work, 10)
    return dict(status="pass" if not differences and respects_limit and io_status and usage == 64 else "failed",
                passed=passed, different=differences, oversize_limit=respects_limit, io_error=io_status,
                usage_error=(usage == 64), failures=failed)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("mizume", type=Path)
    parser.add_argument("work", type=Path, nargs="?")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--seconds", default=140, type=int)
    parser.add_argument("--token-budget", default=180000, type=int)
    parser.add_argument("--arm", action="append", choices=("mizume", "rust", "cpp"))
    parser.add_argument("--repetitions", default=1, type=int)
    parser.add_argument("--case-limit", type=int)
    parser.add_argument("--receipt", choices=("basic", "evidence"))
    parser.add_argument("--compare-receipts", action="store_true")
    args = parser.parse_args()
    args.mizume = args.mizume.resolve()
    if args.serve:
        serve(TOOL, lambda arguments: constructed(args.mizume, args.work.resolve(), arguments,
                                                 receipt=args.receipt))
        return
    order = Random(12419)
    for repetition in range(args.repetitions):
        selected = [("mizume", "basic"), ("mizume", "evidence")] if args.compare_receipts else [
            (arm, args.receipt) for arm in (args.arm or ["mizume", "rust", "cpp"])]
        selected = list(selected)
        order.shuffle(selected)
        for arm, receipt in selected:
            with TemporaryDirectory(prefix=f"mzu-csv-agent-{arm}-") as path:
                work = Path(path).resolve()
                measurements = launch(args, arm, work, receipt)
                grade_result = grade(work, arm, args.case_limit)
                accepted = (grade_result["status"] == "pass" and not measurements["failure"]
                            and measurements["within_token_budget"])
                print(json.dumps(dict(host=platform.platform(), model=args.model, arm=arm, repetition=repetition,
                                      metrics=measurements, grade=grade_result, accepted=bool(accepted),
                                      receipt=receipt)), flush=True)


if __name__ == "__main__":
    main()
