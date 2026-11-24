"""Carry the initial continuation rule through every revision of bat's decoration module."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile

from bat_call_transfer import call_changes, relocate
from bat_layout_history import git, once, shared_number, prepare, number_cases
from bat_paging_retention import full_integration_suite

END = "25f4f96ea3afb6fe44552f3b38ed8b1540ffa1b3"
START = "b327127f373b104b46d062caa5b7016bc02c3a77"
NUMBERS = sorted({0, 1, 2**64-1, *(10**k+d for k in range(1,20) for d in (-1,0,1))})


def initial(source):
    source = once(source, "if line_number > self.cached_wrap_invalid_at {\n            let new_width = self.cached_wrap.width + 1;",
                  "let new_width = self.for_line(line_number, _printer).width;\n        if new_width != self.cached_wrap.width {")
    return re.sub(r"(?m)^ *cached_wrap_invalid_at: (usize|10000),\n", "", source)


def module(source):
    # Exercise the unchanged constructor and formatter. The plain-color adapter
    # models only no-color painting; full CLI tests cover ANSI decoration bytes.
    body = re.search(r'(?m)^#\[derive\([^\n]*\)\]\n(?:pub(?:\(crate\))? )?struct DecorationText\b', source)
    end = re.search(r"(?ms)^impl Decoration for LineNumberDecoration \{.*?^\}", source)
    if not body or not end:
        raise ValueError("line-number implementation not found")
    code = source[body.start():end.end()]
    printer = "InteractivePrinter" if "&InteractivePrinter" in code else "Printer"
    fixture = """
#[derive(Clone, Copy, Debug)] struct Style;
impl Style { fn paint(&self, s: String) -> String { s } }
struct Colors { line_number: Style }
"""
    if "fn for_wrap" in code:
        calls = "let a = obj.for_line(n, &P); let b = obj.for_wrap(n, &P);"
    else:
        calls = "let a = obj.generate(n, false, &P); let b = obj.generate(n, true, &P);"
    return fixture+f"struct {printer};\n"+code+"""
pub fn probe(n: usize) -> bool {
    let obj = LineNumberDecoration::new(&Colors{line_number:Style});
"""+calls.replace("&P", "&"+printer)+"""
    let expected = format!("{n:4}");
    a.text == expected && a.width == expected.len() && b.text == " ".repeat(a.width)
        && b.width == a.width && obj.width() == 4
}
"""


def run(repo, work, release_check=False, fetch=False):
    revs = git(repo, "log", "--follow", "--format=%H", END, "--", "src/decorations.rs").decode().splitlines()[::-1]
    if revs[0] != START:
        raise ValueError("unexpected introduction")
    unique = {}
    def register(text):
        code = module(text)
        fingerprint = sha256(code.encode()).hexdigest()
        unique[fingerprint] = code
        return fingerprint
    results = []
    for rev in revs:
        path, = [p for p in git(repo, "ls-tree", "-r", "--name-only", rev).decode().splitlines() if p.endswith("/decorations.rs")]
        new = git(repo, "show", rev+":"+path).decode()
        conflicts = {}
        if rev == START:
            candidate, decision = initial(new), "initial"
        else:
            subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", prev, rev], check=True)
            changed = git(repo, "diff", "--name-status", prev, rev, "--", path)
            if not changed:
                raise ValueError("tracked file did not change")
            files = [work/k for k in ("local", "ancestor", "incoming")]
            for f, value in zip(files, (candidate, old, new), strict=True):
                f.write_text(value)
            result = subprocess.run(["git", "merge-file", "-p", *files], capture_output=True, text=True)
            if result.returncode == 0:
                candidate, decision = result.stdout, "git"
            elif 1 <= result.returncode <= 127 and "<<<<<<<" in result.stdout:
                candidate, decision = shared_number(new), "reapply_after_conflict"
                for side in ("ours", "theirs"):
                    chosen = subprocess.check_output(["git", "merge-file", "-p", "--"+side, *files], text=True)
                    conflicts[side] = dict(exact=chosen == candidate, same_as_upstream=chosen == new)
                    try:
                        conflicts[side]["module"] = register(chosen)
                    except ValueError:
                        conflicts[side]["status"] = "no_intact_module"
            else:
                raise RuntimeError(result.stderr)
        results.append(dict(rev=rev, path=path, transfer=decision, old=register(new), carried=register(candidate)))
        if conflicts:
            results[-1]["conflict_sides"] = conflicts
        if rev == START:
            migrated, mode = candidate, "initial"
        else:
            files[0].write_text(migrated)
            merged = subprocess.run(["git", "merge-file", "-p", *files], capture_output=True, text=True)
            if merged.returncode == 0:
                migrated, mode = merged.stdout, "git"
            elif 1 <= merged.returncode <= 127 and "<<<<<<<" in merged.stdout:
                diff = git(repo, "diff", "-U0", prev, rev, "--", "*.rs").decode()
                try:
                    migrated, used = relocate(old, migrated, new, call_changes(diff))
                    results[-1]["calls_transferred"] = used
                    mode = "relocate_and_translate"
                except ValueError as error:
                    # Evaluate the local conflict side as a candidate; its native
                    # behavior is independently checked below on every revision.
                    results[-1]["relocation_failure"] = str(error)
                    migrated = subprocess.check_output(["git", "merge-file", "-p", "--ours", *files], text=True)
                    mode = "local_conflict_side"
            else:
                raise RuntimeError(merged.stderr)
        results[-1].update(peer_transfer=mode, peer_carried=register(migrated))
        old, prev = new, rev
    failures, diagnostics = {}, {}
    nums = ", ".join(str(n) for n in NUMBERS)
    for key, code in unique.items():
        path = work/"probe.rs"
        # Compile each side independently. A rejected Rust merge cannot prevent
        # the successful alternatives from being exercised.
        path.write_text(code + f'\nfn main() {{ for n in [{nums}usize] {{ if !probe(n) {{ println!("{{n}}"); }} }} }}')
        exe = work/"probe"
        build = subprocess.run(["rustc", "--edition=2021", "-A", "warnings", "--error-format=json", path, "-o", exe],
                               capture_output=True, text=True)
        if build.returncode:
            errors = [json.loads(line) for line in build.stderr.splitlines()]
            codes = sorted({e["code"]["code"] if e.get("code") else e["message"]
                            for e in errors if e.get("level") == "error" and e.get("spans")})
            if not codes:
                raise RuntimeError(build.stderr[-1500:])
            diagnostics[key] = codes
            continue
        failures[key] = list(map(int, subprocess.check_output([exe], text=True).splitlines()))
    for row in results:
        if row["old"] in diagnostics or row["carried"] in diagnostics or row["peer_carried"] in diagnostics:
            raise ValueError("could not execute the primary comparison")
    report = dict(last=END, inputs=len(NUMBERS), unique_programs=len(unique), revisions=results,
                failed_inputs=failures, compile_diagnostics=diagnostics)

    if release_check:
        project = prepare(repo, work, END, fetch)
        decoration = project / results[-1]["path"]
        if decoration.read_text() != old:
            raise ValueError("tracked module differs from the tagged release")
        home = work / "home"
        home.mkdir()
        states = {}
        suites = {}
        for name, source in (("upstream",old),("peer_carried",migrated)):
            decoration.write_text(source)
            suites[name] = full_integration_suite(project)
            states[name] = number_cases(project/"target/debug/bat", home)
        previous, current = states["upstream"], states["peer_carried"]
        report["release_check"] = dict(cases=len(current), suites=suites,
            source_sha256=sha256(migrated.encode()).hexdigest(),
            failures={name: [k for k,v in rows.items() if not v["ok"]] for name,rows in states.items()},
            changed_previously_correct=[k for k in current if previous[k]["ok"] and previous[k]!=current[k]],
            changed_first_or_frame=[k for k in current if previous[k]["prefix"]!=current[k]["prefix"]])
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("history", type=Path)
    cli.add_argument("--release-check", action="store_true", help="also build both full v0.25.0 programs")
    cli.add_argument("--fetch", action="store_true", help="allow Cargo to fetch release dependencies")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(args.history.resolve(), Path(tmp), args.release_check, args.fetch), indent=2, sort_keys=True))
