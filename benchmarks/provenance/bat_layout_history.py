"""Replay three upstream display-width repairs with ordinary native Rust tools."""
import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from bat_paging_integration import git
from bat_paging_retention import full_integration_suite

BORDER = "f95a23f9482804148923861cc5decf83ca7c3311"
WRAP = "25640a8a81d28384aa58a000c91832f7159d60a9"
NUMBER = "9d77c1373c59f9998b9991f1a58ffc6bf679d087"
DECORATIONS = "src/decorations.rs"
PRINTER = "src/printer.rs"
SGR = re.compile(r"\x1b\[[0-9;]*m")


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"uncertain edit: {old}")
    return source.replace(old, new)


def prepare(repo, work, rev, fetch):
    project = work / rev
    project.mkdir()
    # Only regular source files from the pinned upstream tree are needed.
    with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", rev))) as tar:
        for entry in tar:
            if not entry.isfile():
                continue
            name = Path(entry.name)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError("invalid archive member")
            target = project / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tar.extractfile(entry).read())
            target.chmod(entry.mode & 0o777)
    def cargo(args):
        subprocess.run(["cargo", *args], cwd=project, check=True, stdout=subprocess.DEVNULL)
    network = [] if fetch else ["--offline"]
    if fetch:
        cargo(["fetch", "--locked"])
    if rev == BORDER:
        # url 1.7.0 fails rustc E0713 even with the printer unmodified.
        cargo(["update", *network, "-p", "url", "--precise", "1.7.2"])
    if rev == WRAP:
        cmd = ["cargo", "metadata", "--offline", "--locked", "--format-version=1"]
        meta = json.loads(subprocess.check_output(cmd, cwd=project))
        dep, = [p for p in meta["packages"] if (p["name"], p["version"]) == ("onig_sys", "69.2.0")]
        local = project / "onig-compat"
        shutil.copytree(Path(dep["manifest_path"]).parent, local)
        header = local / "oniguruma/src/oniguruma.h"
        header.write_text(once(header.read_text(), "  struct {\n    OnigUChar* start;",
                               "  struct OnigValueString {\n    OnigUChar* start;"))
        # Old bindgen cannot parse Apple's spelling for this anonymous struct.
        (project / ".cargo").mkdir(exist_ok=True)
        config = project / ".cargo/config.toml"
        if config.exists():
            raise ValueError("an upstream Cargo config already exists")
        config.write_text('[patch.crates-io]\nonig_sys = { path = "onig-compat" }\n')
        cargo(["update", "--offline", "-p", "onig_sys", "--precise", "69.2.0"])
    if fetch:
        cargo(["fetch", "--locked"])
    return project


def remaining_width(source):
    # Recompute the pure expression where its inputs are current. Retain the
    # original allocation hint, which describes the first physical row only.
    initial = re.search(r"let (?:mut )?max_width = (cursor_max - cursor);", source)
    if not initial:
        raise ValueError("remaining-width declaration missing")
    source = once(source, "                            " + initial[0] + "\n", "")
    source = once(source, "String::with_capacity(max_width * 4)",
                  "String::with_capacity((cursor_max - cursor) * 4)")
    source = once(source, "if current_width > max_width {", "if current_width > cursor_max - cursor {")
    return source.replace("                                    max_width = cursor_max;\n", "")


def border_width(source):
    pattern = r'return PrintSegment \{\n            text: self.colors.grid.paint\("│"\).to_string\(\),\n            size: [12],\n        \};'
    new = ('let text = self.colors.grid.paint("│").to_string();\n'
           '        return PrintSegment { size: ::console::measure_text_width(&text), text };')
    source, count = re.subn(pattern, new, source)
    if count != 1:
        raise ValueError("missing or ambiguous grid border")
    return source


def shared_number(source):
    # Use the same formatter for both rows, retaining the common cached blank.
    plain = re.search(r'let plain: String = format!\("(?:\{:4\}|\{line_number:4\})"(?:, line_number)?\);', source)
    if not plain:
        raise ValueError("line number formatter missing")
    source = once(source, "            " + plain[0] + "\n", "")
    source = once(source, "        if continuation {", "        " + plain[0] + "\n        if continuation {")
    source, n = re.subn(r"if line_number >=? self.cached_wrap_invalid_at \{\s*let new_width = self.cached_wrap.width \+ 1;",
                        "if plain.len() != self.cached_wrap.width {\n                let new_width = plain.len();", source)
    if n != 1:
        raise ValueError("absent or ambiguous continuation rule")
    return re.sub(r"(?m)^ *cached_wrap_invalid_at: (usize|10000),\n", "", source)


def carry_width(decorations, printer):
    # Preserve each first-row decoration's measured width for its continuation.
    decorations = decorations.replace("continuation: bool", "continuation: Option<usize>")
    decorations = once(decorations, "if !continuation {", "if continuation.is_none() {")
    decorations = once(decorations, "if continuation {", "if let Some(new_width) = continuation {")
    decorations, n = re.subn(r"if line_number >=? self.cached_wrap_invalid_at \{\s*let new_width = self.cached_wrap.width \+ 1;",
                             "if new_width != self.cached_wrap.width {", decorations)
    if n != 1:
        raise ValueError("missing continuation width")
    decorations = re.sub(r"(?m)^ *cached_wrap_invalid_at: (usize|10000),\n", "", decorations)
    printer = once(printer, "// Line decorations.\n        if self.panel_width",
                   "// Line decorations.\n        let mut first_widths = Vec::new();\n        if self.panel_width")
    printer = once(printer, "generate(line_number, false, self)", "generate(line_number, None, self)")
    printer = once(printer, "cursor_max -= deco.width + 1;", "first_widths.push(deco.width);\n                cursor_max -= deco.width + 1;")
    printer, n = re.subn(r"\.iter\(\)\s*\.map\(\|d\| d\s*\.generate\(line_number, true, self\)",
                         ".iter().zip(&first_widths).map(|(d, width)| d.generate(line_number, Some(*width), self)", printer)
    if n != 1:
        raise ValueError("missing continuation emission")
    return decorations, printer


def build(project, optimized):
    cmd = ["cargo", "build", "--offline", "--locked", "--bin", "bat", "-j3"]
    if optimized:
        cmd.append("--release")
    result = subprocess.run(cmd, cwd=project, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr[-4000:])
    return project / "target" / ("release" if optimized else "debug") / "bat"


def output(exe, home, flags, data):
    env = dict(PATH=os.defpath, HOME=str(home), XDG_CONFIG_HOME=str(home), LANG="C", TERM="xterm-256color")
    return subprocess.run([exe, "--paging=never", *flags], env=env, cwd=home, input=data,
                          capture_output=True, check=True, timeout=30).stdout


def borders(exe, home):
    return {f"{style}/{color}/{n}": output(exe, home, ["--style="+style, "--color="+color],
                                            b"x"*n+b"\n")
            for style in ("numbers,grid", "numbers") for color in ("never", "always") for n in (68,72,73,78,150)}


def wraps(exe, home):
    cases = {}
    for term in (16, 23):
        for style in ("plain", "numbers,grid"):
            for text in ("a"*57, "ab界cde"*9, "ab\u0301cdef"*9):
                for cut in (0, 2, 6):
                    # A change of rendition splits the same text into two input chunks.
                    body = text if not cut else text[:cut]+"\x1b[31m"+text[cut:]+"\x1b[0m"
                    flags = ["--terminal-width="+str(term), "--style="+style, "--color=never",
                             "--decorations=always", "--wrap=character", "--language=txt"]
                    result = output(exe, home, flags, (body+"\n").encode())
                    cases[f"{term}/{style}/{text[:4]}/{cut}"] = result
    return cases


def number_cases(exe, home):
    numbers = [1, 9999, 10000, 10001, 99999, 100000, 100001, 1000000]
    payload = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"*2
    data = bytearray()
    last = 0
    for n in numbers:
        data.extend(b"\n"*(n-last-1) + payload.encode() + b"\n")
        last = n
    cases = {}
    for term in (20, 31):
        for grid in (False, True):
            for color in ("never", "always"):
                flags = ["--no-config", "--language=txt", "--wrap=character", "--decorations=always",
                         "--terminal-width="+str(term), "--color="+color, "--style=numbers"+(",grid" if grid else "")]
                for n in numbers:
                    flags += ["--line-range", f"{n}:{n}"]
                raw = output(exe, home, flags, data)
                raw_lines = raw.decode().splitlines()
                frame = ""
                lines = [SGR.sub("", line) for line in raw_lines]
                if grid:
                    if not (lines[0].startswith("─") and lines[-1].startswith("─")):
                        raise ValueError("unexpected header or footer")
                    frame = raw_lines[0]+"\n"+raw_lines[-1]
                    lines, raw_lines = lines[1:-1], raw_lines[1:-1]
                for n in numbers:
                    first = f"{n:4d}" + (" │ " if grid else " ")
                    following = " "*len(f"{n:4d}") + (" │ " if grid else " ")
                    chars = term-len(first)
                    pieces = [payload[i:i+chars] for i in range(0, len(payload), chars)]
                    expected = [prefix+part for prefix,part in zip([first]+[following]*(len(pieces)-1), pieces)]
                    group, lines = lines[:len(pieces)], lines[len(pieces):]
                    if len(group) != len(expected):
                        raise ValueError("unaccounted rows")
                    rgb, raw_lines = raw_lines[:len(pieces)], raw_lines[len(pieces):]
                    cases[f"{term}/{grid}/{color}/{n}"] = dict(ok=group == expected,
                        raw=sha256("\n".join(rgb).encode()).hexdigest(),
                        prefix=sha256((frame+"\n"+rgb[0]).encode()).hexdigest())
                if lines:
                    raise ValueError("extra rows")
    return cases


def same_outputs(first, second):
    if first.keys() != second.keys():
        raise ValueError("input sets differ")
    return [key for key in first if first[key] != second[key]]


def number_regressions(project, repo):
    # Grade the two ordinary transformations and the reference on a fresh copy
    # of both product files; project is always a private archived checkout.
    original = git(repo, "show", NUMBER+":"+DECORATIONS).decode()
    render = git(repo, "show", NUMBER+":"+PRINTER).decode()
    variants = dict(upstream=(original, render), derived=(shared_number(original), render),
                    retained=carry_width(original, render))
    results = {}
    for name, (decoration, printer) in variants.items():
        (project/DECORATIONS).write_text(decoration)
        (project/PRINTER).write_text(printer)
        results[name] = full_integration_suite(project)
    return results


def run(repo, work, fetch, keep_bins):
    home = work / "home"
    home.mkdir()
    results = {}
    for rev, path, transform, check in [(BORDER, PRINTER, border_width, borders), (WRAP, PRINTER, remaining_width, wraps),
                                       (NUMBER, DECORATIONS, shared_number, number_cases)]:
        project = prepare(repo, work, rev, fetch)
        parent = git(repo, "rev-parse", rev+"^").decode().strip()
        if git(repo, "diff", "--name-only", parent, rev, "--", "src").decode().splitlines() != [path]:
            raise ValueError("unexpected upstream product changes")
        old, fixed = [git(repo, "show", r+":"+path).decode() for r in (parent, rev)]
        derived = transform(old)
        if rev != WRAP and transform(fixed) != derived:
            raise ValueError("new source still depends on the upstream correction")
        states = {}
        sources = dict(parent=old, upstream=fixed, derived=derived)
        for state, text in sources.items():
            (project/path).write_text(text)
            exe = build(project, rev == NUMBER)
            states[state] = check(exe, home)
            if keep_bins and rev == NUMBER:
                shutil.copy2(exe, keep_bins/state)
        if rev == NUMBER:
            measured, forward = carry_width(old, (project/PRINTER).read_text())
            (project/path).write_text(measured)
            (project/PRINTER).write_text(forward)
            exe = build(project, True)
            states["retained"] = check(exe, home)
            if keep_bins:
                shutil.copy2(exe, keep_bins/"retained")
        base, new, candidate = (states[k] for k in sources)
        row = dict(rev=rev, parent=parent, cases=len(base), changed_by_upstream=same_outputs(base,new),
                   differs_from_upstream=same_outputs(new,candidate))
        if rev == NUMBER:
            row["failures"] = {s: [k for k,v in scores.items() if not v["ok"]] for s,scores in states.items()}
            if any(base[k]["prefix"] != value["prefix"] for scores in states.values() for k,value in scores.items()):
                raise ValueError("first physical row or frame changed")
            row["integration_tests"] = number_regressions(project, repo)
            row["retained_vs_reformatted"] = same_outputs(states["derived"], states["retained"])
            row["changed_previously_correct"] = [k for k in new if new[k]["ok"] and new[k] != candidate[k]]
        else:
            row["output_sha256"] = {s: sha256(b"".join(len(v).to_bytes(8,"big")+v for v in scores.values())).hexdigest()
                                    for s,scores in states.items()}
            if rev == WRAP:
                for state, samples in states.items():
                    for key, raw in samples.items():
                        plain = samples[key.rsplit("/",1)[0]+"/0"]
                        if SGR.sub("", raw.decode()) != SGR.sub("", plain.decode()):
                            row.setdefault("chunk_dependent", {}).setdefault(state, []).append(key)
        results[rev] = row
    return results


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("history", type=Path)
    cli.add_argument("--fetch", action="store_true")
    cli.add_argument("--keep-bins", type=Path, help="empty directory for the optimized timing binaries")
    args = cli.parse_args()
    if args.keep_bins is not None and (not args.keep_bins.is_dir() or any(args.keep_bins.iterdir())):
        cli.error("--keep-bins must be an existing, empty directory")
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(args.history.resolve(), Path(tmp), args.fetch, args.keep_bins), indent=2, sort_keys=True))
