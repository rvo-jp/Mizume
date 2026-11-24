"""Recover same-argument API substitutions from single-line upstream Git edits."""
from collections import defaultdict
import json
import re
import subprocess

# Bound the grammar to method/associated calls with no arguments or one simple literal argument.
CALL = re.compile(rb'(?:\.|::)(\w+)\((?:"[\w-]+"|true|false)?\)')


def historical_substitutions(repo, start, finish, paths):
    rules = defaultdict(lambda: defaultdict(set))
    history = subprocess.check_output([
        "git", "-C", repo, "log", "--first-parent", "--diff-merges=first-parent",
        "--format=REVISION:%H", "-p", "-U0", start + ".." + finish, "--", *paths,
    ])
    for block in re.split(rb"(?m)^REVISION:", history)[1:]:
        rev, delta = block.split(b"\n", 1)
        path = None
        lines = delta.splitlines()
        for i, line in enumerate(lines):
            if line.startswith(b"+++ b/"):
                path = line[6:].decode()
            if not re.match(rb"^@@ -\d+(?:,1)? \+\d+(?:,1)? @@", line):
                continue
            old, new = lines[i+1:i+3]
            if not old.startswith(b"-") or not new.startswith(b"+"):
                raise ValueError("malformed single-line change")
            old, new = old[1:], new[1:]
            for call in CALL.finditer(old):
                left, right = old[:call.start()], old[call.end():]
                if not new.startswith(left) or not new.endswith(right):
                    continue
                end = len(new) - len(right)
                replacement = new[len(left):end]
                original = call[0]
                # Preserve the literal at the call boundary, including when
                # the new method acquires a type parameter and a suffix.
                args = original[original.index(b"("):]
                prefix = rb"::" if original.startswith(b"::") else rb"\."
                if original != replacement and re.match(prefix + rb"\w+(?:::<[^<>]+>)?" + re.escape(args), replacement):
                    rules[path, original][replacement].add(rev.decode())
    return rules


def diagnostics(project):
    cmd = ["cargo", "check", "--offline", "--locked", "--bin", "bat", "-j3",
           "--target-dir", project / "target", "--message-format=json"]
    check = subprocess.run(cmd, cwd=project, capture_output=True, text=True)
    errors = []
    for line in check.stdout.splitlines():
        item = json.loads(line)
        if item["reason"] == "compiler-message" and item["message"]["level"] == "error":
            errors.append(item["message"])
    if bool(check.returncode) != bool(errors):
        raise RuntimeError(check.stderr[-1500:])
    return errors


def repair(project, rules, errors, paths):
    """Only replace the missing member singled out by rustc when history agrees."""
    applied = []
    seen = set()
    while errors:
        pending = {}
        for error in errors:
            if (error["code"] or {}).get("code") != "E0599":
                continue
            for span in error["spans"]:
                path = span["file_name"]
                if not span["is_primary"] or path not in paths:
                    continue
                data = (project / path).read_bytes()
                for call in CALL.finditer(data, max(0, span["byte_start"]-2), span["byte_end"]+128):
                    if call.span(1) != (span["byte_start"], span["byte_end"]):
                        continue
                    options = rules.get((path, call[0]), {})
                    if len(options) == 1:
                        replacement, = options
                        pending[path, call.start(), call.end()] = (call[0], replacement, sorted(options[replacement]))
        if not pending:
            break
        signature = tuple((project / path).read_bytes() for path in paths)
        if signature in seen:
            raise ValueError("substitution cycle")
        seen.add(signature)
        for (path, start, end), (before, after, revs) in sorted(pending.items(), reverse=True):
            file = project / path
            data = file.read_bytes()
            if data[start:end] != before:
                raise ValueError("overlapping rustc spans")
            file.write_bytes(data[:start] + after + data[end:])
            applied.append((before.decode(), after.decode(), tuple(revs)))
        errors = diagnostics(project)
    return errors, applied
