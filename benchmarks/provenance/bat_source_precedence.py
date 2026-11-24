"""Find where bat can implement priority among configuration, environment and the command line."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from bat_layout_history import prepare
from bat_paging import build, official_tests
from bat_paging_history import git
from bat_position_contract import APP

SOURCE_MERGE = "78a67ac77e689e132193476f37f7bb69a9571304"


def collision(project):
    path = project / APP
    original = path.read_text()
    marker = "        Ok(clap_app::build_app(interactive_output).get_matches_from(args))"
    if original.count(marker) != 1:
        raise ValueError("unknown argument parser entry")
    (project/"tab.txt").write_bytes(b"A\tZ\n")
    config = project/"test-config"
    record = project/"parser-input"
    env = dict(PATH=os.defpath, HOME=str(project), LC_ALL="C", BAT_CONFIG_PATH=str(config),
               BAT_TABS="4", COCTRA_ARGV=str(record))
    def run(binary, from_file):
        config.write_text("--tabs=2\n" if from_file else "")
        args = [] if from_file else ["--tabs=2"]
        return subprocess.check_output([binary, *args, "--style=plain", "--decorations=always", "--paging=never", "--color=never", "tab.txt"],
                                       env=env, cwd=project)
    binary = build(project)
    expected = [run(binary, where) for where in (True, False)]
    probe = r"""
        use std::os::unix::ffi::OsStrExt;
        let mut bytes = Vec::new();
        for a in &args {
            bytes.extend_from_slice(a.as_os_str().as_bytes());
            bytes.push(0);
        }
        std::fs::write(std::env::var_os("COCTRA_ARGV").unwrap(), bytes).unwrap();
"""
    path.write_text(original.replace(marker, probe + marker))
    try:
        instrumented = build(project)
        rows, vectors = [], []
        for from_file, wanted in zip((True, False), expected, strict=True):
            record.unlink(missing_ok=True)
            if run(instrumented, from_file) != wanted:
                raise ValueError("instrumentation changed stdout")
            raw = record.read_bytes()
            vectors.append(raw)
            argv = raw.split(b"\x00")
            if argv[0] != os.fsencode(instrumented) or argv[-1]:
                raise ValueError("invalid argv recording")
            rows.append(dict(source="config" if from_file else "cli", parser_args=[a.decode() for a in argv[1:-1]],
                             stdout=wanted.decode()))
        return dict(identical_parser_input=vectors[0]==vectors[1], environment_tabs=env["BAT_TABS"], rows=rows)
    finally:
        path.write_text(original)


def tab_outputs(project):
    binary = build(project)
    (project/"tab.txt").write_bytes(b"A\tZ\n")
    config = project/"test-config"
    outcomes = {}
    for name, cfg, opts, value, argv in (
        ("env_only", "", None, "4", []), ("cli_only", "", None, None, ["--tabs=2"]),
        ("config_env", "--tabs=2", None, "4", []), ("env_cli", "", None, "4", ["--tabs=2"]),
        ("opts_env", "", "--tabs=2", "4", []), ("no_config", "--tabs=2", None, "4", ["--no-config"]),
        ("no_config_bad_env", "", None, "bogus", ["--no-config"]),
        ("bad_env", "", None, "bogus", []),
        ("bad_env_valid_cli", "", None, "bogus", ["--tabs=2"]),
        ("empty_env", "", None, "", [])):
        config.write_text(cfg)
        env = dict(PATH=os.defpath, HOME=str(project), LC_ALL="C", BAT_CONFIG_PATH=str(config))
        if opts is not None:
            env["BAT_OPTS"] = opts
        if value is not None:
            env["BAT_TABS"] = value
        cmd = [binary, *argv, "--style=plain", "--decorations=always", "--paging=never", "--color=never", "tab.txt"]
        result = subprocess.run(cmd, env=env, cwd=project, capture_output=True)
        outcomes[name] = dict(status=result.returncode, stdout=result.stdout.decode())
    config.write_text("")
    env = dict(PATH=os.defpath, HOME=str(project), LC_ALL="C", BAT_CONFIG_PATH=str(config), BAT_TABS="bogus")
    help_run = subprocess.run([binary, "cache", "--help"], env=env, cwd=project, capture_output=True)
    outcomes["cache_bad_env"] = dict(status=help_run.returncode, stdout_sha256=sha256(help_run.stdout).hexdigest())
    return outcomes


def select_insertion(parent, merged):
    path = parent / APP
    original = path.read_text()
    pairs = re.findall(r'\.get_one::<String>\("([\w-]+)"\)\s*\.map\(String::from\)\s*'
                       r'\.or_else\(\|\| env::var\("([A-Z_]+)"\)\.ok\(\)\)', original)
    var, = [var for key, var in pairs if key == "tabs"]
    # Three possible ranks within the normal config/CLI merge. Keep argv[0]
    # fixed. Old observations from each single source define the expectations.
    first = "            args.insert(0, cli_args.next().unwrap());"
    last = "            cli_args.for_each(|a| args.push(a));"
    if original.count(first) != 1 or original.count(last) != 1:
        raise ValueError("unrecognized merge of config and CLI")
    base = tab_outputs(parent)
    if base["env_only"] == base["cli_only"] or any(base[k]["status"] for k in ("env_only","cli_only")):
        raise ValueError("two sources need distinct visible outcomes")
    states = {}
    sources = {}
    for name, anchor, add in (("before_config", first, "args.insert(1, flag);"),
                              ("between_config_and_cli", first, "args.push(flag);"),
                              ("after_cli", last, "args.push(flag);")):
        insertion = ('\n            if let Ok(value) = env::var("' + var + '") {\n'
                     '                let flag = format!("--tabs={}", value).into();\n'
                     '                ' + add + '\n            }')
        sources[name] = original.replace(anchor, anchor + insertion)
        path.write_text(sources[name])
        states[name] = tab_outputs(parent)
    winner, = [name for name,row in states.items() if row["config_env"] == base["env_only"]
               and row["env_cli"] == base["cli_only"]]
    normal = sources[winner]
    bypass = "            wild::args_os().collect::<Vec<_>>()"
    predicate, = re.findall(r"let args = if ([^\n]+)\n\s+\|\| wild::args_os", original)
    if normal.count(bypass) != 1:
        raise ValueError("unsupported alternate input path")
    routes = {"unchanged": normal}
    for name, guard in (("both", "true"), ("cache_only", predicate), ("except_cache", f"!({predicate})")):
        code = ("            let mut args = wild::args_os().collect::<Vec<_>>();\n"
                f'            if {guard} {{\n                if let Ok(value) = env::var("{var}") {{\n'
                '                    args.insert(1, format!("--tabs={}", value).into());\n'
                '                }\n            }\n            args')
        routes[name] = normal.replace(bypass, code)
    bypass_results = {}
    for name, source in routes.items():
        path.write_text(source)
        bypass_results[name] = tab_outputs(parent)
    # --no-config suppresses the config file; require ordinary validation of
    # an invalid environment value there. The cache subcommand keeps its old behavior.
    # Compare the exit status against an equivalent invalid value on the normal path.
    route, = [name for name, obs in bypass_results.items() if
              obs["no_config_bad_env"] == states[winner]["bad_env"]
              and obs["cache_bad_env"] == base["cache_bad_env"]]
    path.write_text(routes[route])
    # Only now expose the merged product and its three new tabs integration tests.
    old_tests = parent/"tests/integration_tests.rs"
    saved = old_tests.read_bytes()
    fixture = parent/"tests/examples/bat-tabs.conf"
    if fixture.exists():
        raise ValueError("new test fixture already exists")
    try:
        old_tests.write_bytes((merged/"tests/integration_tests.rs").read_bytes())
        fixture.write_bytes((merged/"tests/examples/bat-tabs.conf").read_bytes())
        names = re.findall(r"^fn (tabs_4_(?:env_overrides_config|arg_overrides_env(?:_noconfig)?))\(", old_tests.read_text(), re.M)
        if len(names) != 3:
            raise ValueError("expected three independent tabs tests")
        official = official_tests(parent, dict(FAIL_TO_PASS=names, PASS_TO_PASS=[]))
    finally:
        path.write_text(original)
        old_tests.write_bytes(saved)
        fixture.unlink(missing_ok=True)
    return dict(mapping=pairs, original=base, placements=states, selected=winner, bypass=bypass_results, selected_bypass=route, tests=official,
                upstream=tab_outputs(merged))


def source_history(repo, work, fetch):
    refs = [git(repo, "rev-parse", SOURCE_MERGE+"^1"), SOURCE_MERGE]
    projects = [prepare(repo, work, rev, fetch) for rev in refs]
    with ThreadPoolExecutor(max_workers=2) as pool:
        captures = dict(zip(refs, pool.map(collision, projects), strict=True))
    return dict(captures=captures, selection=select_insertion(*projects), later=subsequent_mappings(repo))


def subsequent_mappings(repo):
    # Follow every mainline modification to the owner, up to the pinned #3108 base.
    end = "2be3a14a7e2c74360765a5fa213750f727f2c5bb"
    span = SOURCE_MERGE + ".." + end
    path = "src/bin/bat/config.rs"
    commits = git(repo, "rev-list", "--reverse", "--first-parent", span, "--", path).splitlines()
    rows = []
    for rev in [SOURCE_MERGE, *commits]:
        source = git(repo, "show", rev+":"+path)
        body, = re.findall(r"pub fn get_args_from_env_vars\(\)[^{]+\{(.*?)^\}", source, re.M | re.S)
        entries = re.findall(r'\("(--[\w-]+)", "(BAT_[A-Z_]+)"\)', body)
        if not entries or len(set(entries)) != len(entries) or body.count('"BAT_') != len(entries):
            raise ValueError("unsupported environment declaration")
        rows.append(dict(commit=rev, entries=entries))
    return dict(end=end, commits=int(git(repo, "rev-list", "--count", "--first-parent", span)), owners=rows)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repo", type=Path)
    cli.add_argument("--fetch", action="store_true")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        repo = args.repo.resolve()
        work = Path(tmp)
        print(json.dumps(source_history(repo, work, args.fetch), indent=2, sort_keys=True))
