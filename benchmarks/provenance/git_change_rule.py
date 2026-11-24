"""Infer a guarded assignment rewrite from one Git edit and check its precondition at later sites."""
import argparse
from collections import defaultdict
import hashlib
from itertools import product
import json
from pathlib import Path
import re
import subprocess
import tempfile

from native_source import extract, patch

CHANGE = "13092a916d7b8211fd828a6a7ee0d3cefff995e1"
BEFORE = "74eeaf7b72a94bd3e0ff275edb90e6ee2423b529"
REVISIONS = (BEFORE, "6cd33dceed60949e2dbc32e3f0f5e67c4c882e1e", "683c54c999c301c2cd6f715c411407c413b1d84e")
FLAGS = ["-std=gnu99", "-I.", "-DNO_GETTEXT", "-DNO_CURL", "-DNO_OPENSSL", '-DSHA1_HEADER="block-sha1/sha1.h"']
FLAGS += ['-DGIT_HTML_PATH="doc"', '-DGIT_MAN_PATH="man"', '-DGIT_INFO_PATH="info"']
# Candidate syntax on the pinned snapshots. This does not establish that a
# read is free of volatile effects or that every candidate is safe to rewrite.
PLACE = r"[A-Za-z_]\w*(?:(?:->|\.)\w+|\[\w+\])*"
SITE = re.compile(rf"if\s*\(\s*(?P<src>{PLACE})\s*\)\s*(?P<brace>\{{)?\s*(?P<dst>{PLACE})\s*=\s*"
                  rf"(?P<callee>\w+)\s*\(\s*(?P=src)\s*\)\s*;")


def learn(files):
    # The narrow edit grammar is fixed in advance; both function names and
    # the correspondence between source, destination and result come from the edit.
    for f in files:
        if not f["filename"].endswith(".c"):
            continue
        before, after = [], []
        for line in f["patch"].splitlines():
            if line.startswith("-"):
                before.append(line[1:])
            elif line.startswith("+"):
                after.append(line[1:])
        src = SITE.fullmatch(" ".join(before).strip())
        dst = re.fullmatch(rf"({PLACE})\s*=\s*(\w+)\(({PLACE})\);", " ".join(after).strip())
        if src and dst and src["src"] != src["dst"] and (src["dst"], src["src"]) == (dst[1], dst[3]):
            return f["filename"], src["callee"], dst[2]
    raise ValueError("no isolated positive example")


def run_spatch(project, work, spatch, lib, old, new, braced):
    begin, end = ("{", "}") if braced else ("", "")
    rule = work / "learned.cocci"
    rule.write_text(f"@@\nexpression E,V;\n@@\n- if (E) {begin} V = {old}(E); {end}\n+ V = {new}(E);\n")
    files = sorted(str(f.relative_to(project)) for f in project.rglob("*.c") if old.encode() in f.read_bytes())
    cmd = [spatch, "--sp-file", rule, "--jobs", "4", "--patch", "."]
    if lib:
        cmd += ["--iso-file", lib / "standard.iso", "--macro-file-builtins", lib / "standard.h"]
    result = subprocess.run([*cmd, *files], cwd=project, capture_output=True, text=True, check=True)
    return result.stdout


def locations(project, diff, old):
    rows = []
    for chunk in diff.split("diff -u -p ")[1:]:
        path = re.search(r"^\+\+\+ b/(\S+)$", chunk, re.M)[1]
        lines = (project / path).read_text().splitlines()
        for line in chunk.splitlines():
            if line.startswith("@@ "):
                n = int(re.match(r"@@ -(\d+)", line)[1])
            elif line.startswith(("--- ", "+++ ")):
                continue
            elif line.startswith("-"):
                if re.match(r"-\s*if\s*\(", line):
                    m = SITE.match("\n".join(lines[n-1:n+6]).lstrip())
                    if not m or m["callee"] != old:
                        raise ValueError(f"unmodeled place at {path}:{n}")
                    rows.append((path, n, m["src"], m["dst"], bool(m["brace"])))
                n += 1
            elif line.startswith(" "):
                n += 1
    if len(rows) != sum(1 for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")):
        raise ValueError("not a one-assignment replacement per match")
    return rows


def compile_client(project, work, name):
    binary = work / name
    subprocess.run(["clang", *FLAGS, "-O1", "-Wl,-dead_strip", Path(__file__).with_name(name + ".c"),
                    "-o", binary], cwd=project, check=True)
    return binary


def client(project, work):
    binary = compile_client(project, work, "git_status_client")
    return {(src, dst, status): subprocess.check_output([binary, dst, src, status], text=True).rstrip("\n")
            for src, dst, status in product(("null", "", "fresh"), ("null", "", "prior"), ("ok", "ng"))}


def derive_guard(before, after):
    if before.keys() != after.keys():
        raise ValueError("incomparable client cases")
    table = defaultdict(set)
    for (src, dst, status), value in before.items():
        table[(src != "null", dst != "null")].add(value == after[src, dst, status])
    if len(table) != 4 or any(len(values) != 1 for values in table.values()):
        raise ValueError("nullness alone cannot represent observations")
    failures = [bits for bits, values in sorted(table.items()) if values == {False}]
    # Conjoin the negation of each observed bad row to form the site obligation.
    clauses = ["!(" + " && ".join(f"({place}) {'!=' if bit else '=='} 0" for place, bit in zip(("{src}", "{dst}"), bits)) + ")"
               for bits in failures]
    return " && ".join(clauses) or "1"


def wrapper_index(project, work):
    """Build a Clang CTU index for this C file's externally defined functions."""
    index = work / ("ctu-" + project.name)
    index.mkdir()
    subprocess.run(["clang", *FLAGS, "-emit-ast", "wrapper.c", "-o", index / "wrapper.ast"], cwd=project, check=True)
    ir = subprocess.check_output(["clang", *FLAGS, "-S", "-emit-llvm", "wrapper.c", "-o", "-"],
                                 cwd=project, text=True)
    names = re.findall(r"^define (?!internal |private )[^\n@]*@([A-Za-z_]\w*)\(", ir, re.M)
    usrs = ["c:@F@" + n for n in sorted(set(names))]
    (index / "externalDefMap.txt").write_text("".join(f"{len(u)}:{u} wrapper.ast\n" for u in usrs))
    return index


def analyze(project, path, sites, guard, index=None):
    lines = (project / path).read_text().splitlines(keepends=True)
    checks = defaultdict(list)
    for _, n, src, dst, _ in sites:
        # Git functions in these snapshots put their opening brace at column zero.
        start = max(i for i in range(n-1) if lines[i].rstrip() == "{")
        header = "".join(lines[:start]).rsplit("\n\n", 1)[-1]
        name = re.search(r"(\w+)\s*\([^;{}]*\)\s*$", header)[1]
        checks[name].append(n)
        lines[n-1] = re.sub(r"\bif\s*\(\s*" + re.escape(src) + r"\s*\)",
                             "if ((clang_analyzer_eval(" + guard.format(src=src, dst=dst) + "), " + src + "))",
                             lines[n-1], count=1)
        if "clang_analyzer_eval" not in lines[n-1]:
            raise ValueError("unsupported multiline condition")
    text = "void clang_analyzer_eval(int);\n" + "".join(lines)
    extra = []
    if index:
        extra = ["-Xanalyzer", "-analyzer-config", "-Xanalyzer",
                 f"ctu-dir={index},experimental-enable-naive-ctu-analysis=true,ctu-phase1-inlining=all,display-ctu-progress=true"]
    output = {}
    imported = []
    for func, numbers in checks.items():
        result = subprocess.run(["clang", "--analyze", *FLAGS, "-iquote", str(Path(path).parent),
                                 "-Xanalyzer", "-analyzer-checker=debug.ExprInspection",
                                 "-Xanalyzer", "-analyze-function="+func,
                                 *extra, "-x", "c", "-", "-o", "/dev/null"], input=text, cwd=project,
                                capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(path + ": " + result.stderr[:2400])
        if "CTU loaded AST file:" in result.stderr:
            imported.append(func)
        for n in numbers:
            values = re.findall(rf"^<stdin>:{n+1}:\d+: warning: (\w+) \[debug.ExprInspection\]",
                                result.stderr, re.M)
            output[n] = sorted(set(values))
    return output, sorted(imported)


def retained_branch(project, path, sites, old, new):
    source = (project / path).read_text()
    lines = source.splitlines(keepends=True)
    for _, n, src, dst, _ in sorted(sites, reverse=True):
        start = sum(map(len, lines[:n-1]))
        start += len(lines[n-1]) - len(lines[n-1].lstrip())
        m = SITE.match(source, start)
        if not m or (m["src"], m["dst"], m["callee"]) != (src, dst, old):
            raise ValueError("source site changed")
        begin, end = m.span("callee")
        source = source[:begin] + new + source[end:]
    return source


def assembly(project, path):
    return subprocess.run(["clang", *FLAGS, "-O2", "-S", path, "-o", "-"], cwd=project,
                          check=True, capture_output=True).stdout


def study(root, spatch, lib):
    record = json.loads((root / (CHANGE+".json")).read_bytes())
    if record["sha"] != CHANGE or record["parents"][0]["sha"] != BEFORE:
        raise ValueError("unexpected training revision")
    files = record["files"]
    training, old, new = learn(files)
    data = dict(example=training, old=old, new=new, revisions={})
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        for rev in REVISIONS:
            project = work / rev
            extract(root, rev, project, "git")
            sites = set()
            matches = {}
            for braced in (False, True):
                diff = run_spatch(project, work, spatch, lib, old, new, braced)
                found = locations(project, diff, old)
                matches["including_braces" if braced else "as_learned"] = len(found)
                sites.update(found)
                if rev == REVISIONS[1] and braced:
                    for version in ("original", "rewritten"):
                        if version == "rewritten":
                            patch(project, diff)
                        binary = compile_client(project, work, "git_reftable_client")
                        result = subprocess.check_output([binary], text=True).strip()
                        if result != "3 reference and 81 log copies":
                            raise ValueError("incomplete reftable check")
                        data.setdefault("reftable_checks", {})[version] = result
                    patch(project, diff, reverse=True)
                if rev == BEFORE and not braced:
                    original = client(project, work)
                    patch(project, diff)
                    changed = client(project, work)
                    products = [f for f in files if f["filename"].endswith(".c")]
                    # Git blob IDs verify exact file bytes after replay, not just hit counts.
                    for f in products:
                        blob = (project / f["filename"]).read_bytes()
                        if hashlib.sha1(f"blob {len(blob)}\0".encode()+blob).hexdigest() != f["sha"]:
                            raise ValueError("upstream blob differs: "+f["filename"])
                    if {s[0] for s in sites} != {f["filename"] for f in products}:
                        raise ValueError("replay changed a different set of files")
                    patch(project, diff, reverse=True)
                    guard = derive_guard(original, changed)
                    data.update(guard=guard, upstream_files=len(products), client_cases=len(original),
                                differences=[dict(source=s, destination=d, status=t, old=v, new=changed[s,d,t])
                                             for (s,d,t),v in original.items() if changed[s,d,t] != v])
            rows = []
            same_assembly = {}
            imports = {}
            index = wrapper_index(project, work)
            for path in sorted({s[0] for s in sites}):
                local = sorted(s for s in sites if s[0] == path)
                opaque, _ = analyze(project, path, local, guard)
                exposed, imports[path] = analyze(project, path, local, guard, index)
                rows.extend(dict(file=path, line=n, source=src, destination=dst, braced=b,
                                 translation_unit=opaque[n], cross_unit=exposed[n]) for _,n,src,dst,b in local)
                source = project / path
                before_text = source.read_bytes()
                before_asm = assembly(project, path)
                source.write_text(retained_branch(project, path, local, old, new))
                same_assembly[path] = before_asm == assembly(project, path)
                if rev == BEFORE and path == "send-pack.c":
                    kept = client(project, work)
                    if kept != original:
                        raise ValueError("retaining the original condition changed client output")
                    data["retained_client_cases"] = len(kept)
                source.write_bytes(before_text)
            data["revisions"][rev] = dict(sites=rows, matches=matches, imported_in=imports,
                                          retained_branch_same_assembly=same_assembly)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--spatch", default="spatch")
    parser.add_argument("--cocci-lib", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(args.root, args.spatch, args.cocci_lib), indent=2, sort_keys=True))
