"""Locate a product decision and enumerate unsigned observations from its locked dependency."""
import json
from pathlib import Path
import re
import subprocess

UINT = r"(?:u8|u16|u32|u64|usize)"


def cargo(project, *args):
    return subprocess.check_output(["cargo", *args], cwd=project, text=True)


def declarations(project):
    for path in sorted((project / "src").rglob("*.rs")):
        text = path.read_text()
        entries = list(re.finditer(r'Arg::(?:new|with_name)\("([^"]+)"\)', text))
        for n, entry in enumerate(entries):
            end = entries[n+1].start() if n+1 < len(entries) else len(text)
            yield path, entry[1], entry.end(), text[entry.end():end]


def argument_ids(project, words):
    spellings = set()
    for word in words:
        if word.startswith("--"):
            spellings.add(word.split("=")[0])
        elif word.startswith("-"):
            spellings.update("-" + char for char in word[1:])
    ids = {flag: set() for flag in spellings}
    for _, key, _, block in declarations(project):
        for method, name in re.findall(r"""\.(long|short)\(["']([\w-]+)["']\)""", block):
            flag = ("--" if method == "long" else "-") + name
            if flag in ids:
                ids[flag].add(key)
    if not ids or any(len(names) != 1 for names in ids.values()):
        raise ValueError(("unresolved argument spelling", ids))
    return sorted({next(iter(names)) for names in ids.values()})


def relations(project, keys):
    # A single-literal builder call in one affected declaration naming another.
    # Its method need not be known. The operating scope is a formatted chain.
    edges = {}
    for path, owner, start, block in declarations(project):
        if owner not in keys:
            continue
        for row in re.finditer(r'(?m)^ +\.(\w+)\("([^"]+)"\)\n', block):
            if row[2] in keys and row[2] != owner:
                key = (owner, row[1], row[2])
                if key in edges:
                    raise ValueError(("ambiguous relation", key))
                edges[key] = (path, start+row.start(), start+row.end())
    return edges


def locate(project, keys):
    # Use debug local names/types from rustc; allow exactly one corresponding
    # let-match with the same receiver and literal keys in formatted Rust.
    artifacts = cargo(project, "rustc", "--offline", "--locked", "--bin", "bat", "-j3",
                      "--target-dir", project / "target", "--message-format=json", "--", "--emit=mir")
    executable, = [Path(row["executable"]) for line in artifacts.splitlines()
                   if (row := json.loads(line)).get("executable") and row["target"]["name"] == "bat"]
    mir, = (executable.parent / "deps").glob("bat-*.mir")
    sites = []
    for body in re.split(r"(?m)^fn ", mir.read_text())[1:]:
        signature = body.splitlines()[0]
        info = re.search(r"<impl at ([^:]+):\d+:\d+: [^>]+>::(\w+)\(", signature)
        if not info or not all(f'const "{key}"' in body for key in keys):
            continue
        path = project / info[1]
        text = path.read_text()
        method, = re.finditer(r"(?m)^    (?:pub )?fn " + re.escape(info[2]) + r"\(", text)
        end = text.index("\n    }", method.end())
        pat = r"(?m)^( +)let (\w+) = match (self\.\w+)\.[^\n]+?\{\n([\s\S]*?)^\1\};"
        for match in re.finditer(pat, text[method.start():end]):
            indent, local, receiver, _ = match.groups()
            if not all(re.search(re.escape(receiver) + r'\.\w+(?:::[^()]+)?\("' + re.escape(k) + r'"\)', match[0])
                       for k in keys):
                continue
            tmp, = re.findall(r"debug " + local + r" => (_\d+);", body)
            typ, = re.findall(r"let (?:mut )?" + tmp + r": ([\w:]+);", body)
            enum = typ.split("::")[-1]
            actions = sorted(set(re.findall(r"\b" + enum + r"::\w+\b", match[0])))
            if not actions:
                continue
            field = receiver.split(".")[-1]
            declarations = re.findall(r"(?ms)^(?:pub )?struct \w+[^\n]*?\{(.*?)^\}", text)
            struct, = {s for decl in declarations for s in re.findall(r"(?m)^ +(?:pub )?" + field + r": (\w+)", decl)}
            module, = set(re.findall(r"use (\w+)::" + struct + r";", text))
            if not re.search(r"&" + module + "::" + struct + r"\b", body):
                raise ValueError("receiver type disagrees with MIR")
            calls = re.findall(re.escape(receiver) + r'\.(\w+)(?:::[^()]+)?\("([^"]+)"\)', match[0])
            sites.append((path, method.start()+match.end(), indent, receiver, local, actions, module, struct, calls))
    if len(sites) != 1:
        raise ValueError(("ambiguous decision", [s[4] for s in sites]))
    return sites[0]


def methods(project, module, struct):
    metadata = json.loads(cargo(project, "metadata", "--offline", "--locked", "--format-version", "1"))
    nodes = {node["id"]: node for node in metadata["resolve"]["nodes"]}
    packages = {p["id"]: p for p in metadata["packages"]}
    root = nodes[metadata["resolve"]["root"]]
    start, = [d["pkg"] for d in root["deps"] if d["name"] == module]
    pending, seen = [start], set()
    surfaces = []
    while pending:
        pkg = pending.pop()
        if pkg in seen:
            continue
        seen.add(pkg)
        pending.extend(d["pkg"] for d in nodes[pkg]["deps"]
                       if any(k["kind"] is None for k in d["dep_kinds"]))
        for path in (Path(packages[pkg]["manifest_path"]).parent / "src").rglob("*.rs"):
            source = path.read_text()
            if re.search(r"(?m)^pub struct " + struct + r"\b", source):
                surfaces.append((pkg, source))
    (pkg, source), = surfaces
    # These two versions implement the receiver and their public iterator
    # types in this file. Skip generic value getters and mutable operations.
    items = dict(re.findall(r"impl(?:<[^>]+>)? Iterator for (\w+)[^\n]* \{\s*type Item = (" + UINT + ");", source))
    entries = []
    for impl in re.finditer(r"(?ms)^impl(?:<[^>]+>)? " + struct + r"(?:<[^>]+>)? \{(.*?)^\}", source):
        for match in re.finditer(r"pub fn (\w+)([^{};]+?)\s*\{", impl[1]):
            name, sig = match.groups()
            typ = re.fullmatch(r"(?:<\w+: AsRef<str>>)?\(\s*&(?:'\w+ )?self,\s*\w+: (?:&str|S),?\s*\)\s*->\s*(.+)", sig.strip(), re.S)
            if not typ:
                continue
            ret = typ[1].strip()
            if re.fullmatch(UINT, ret):
                entries.append((name, "scalar"))
            elif re.fullmatch("Option<" + UINT + ">", ret):
                entries.append((name, "optional"))
            elif (it := re.fullmatch(r"Option<(\w+)(?:<'\w+>)?>", ret)) and it[1] in items:
                entries.append((name, "iterator"))
    return packages[pkg]["name"] + "@" + packages[pkg]["version"], sorted(entries)


def numeric_fields(keys, receiver, calls, api):
    fields = {}
    for method, kind in api:
        for key in keys:
            call = f'{receiver}.{method}("{key}")'
            group = method
            if kind == "scalar":
                # An infallible getter can still require a particular ArgAction;
                # restrict it to a typed use already present in this consumer.
                if (method, key) in calls:
                    fields[(group, key)] = f"Some({call} as u64)"
            elif kind == "optional":
                fields[(group, key)] = f"{call}.map(|v| v as u64)"
            else:
                for op in ("next", "last"):
                    fields[(method + "/" + op, key)] = f"{call}.and_then(|mut it| it.{op}()).map(|v| v as u64)"
    return fields
