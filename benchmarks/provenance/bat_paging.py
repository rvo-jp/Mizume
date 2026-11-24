"""Replay bat paging changes and a bounded repair derived from the original option help."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import subprocess
import tempfile
from statistics import median

from maintenance_ci import MEASUREMENTS
from maintenance_traces import missing_tool_calls
from native_source import extract, patch

KEYS = ("sharkdp__bat-2201", "sharkdp__bat-3108")
BASE_OPTIONS = ("--color=never", "--decorations=always", "--terminal-width=40", "--style=numbers")
MODES = ("always", "never", "auto")
MARKER = b"pager started\n"
PAYLOAD = b"sample value\n"


def build(project):
    result = subprocess.run(["cargo", "build", "--offline", "--locked", "--bin", "bat", "-j3",
                             "--target-dir", project / "target"], cwd=project, capture_output=True)
    if result.returncode:
        log = result.stderr.decode()
        errors = [line for line in log.splitlines() if "error:" in line or "fatal:" in line]
        raise RuntimeError("\n".join(errors[:12]) + "\n" + log[-1200:])
    return project / "target/debug/bat"


def aliases(binary, env):
    output = subprocess.check_output([binary, "--help"], env=env, text=True)
    help_text = " ".join(output.split())
    single, double = re.search(r"This is an alias for '([^']+)'. When '-p' is used twice .*?"
                               r"\(alias for '([^']+)'\)", help_text).groups()
    disable = re.search(r"To disable the pager, use '?([^' ]+)' or its alias,\s*'-P'", help_text)[1]
    return {"PLAIN_ALIAS": single, "DOUBLE_ALIAS": double, "PAGING_ALIAS": disable}


def install(project, rules):
    path = project / "src/bin/bat/app.rs"
    text = path.read_text()
    marker = ".get_matches_from(args)"
    if text.count(marker) != 1:
        raise ValueError("cannot identify parser entry")
    definitions = [f"const {name}: &str = {json.dumps(value)};" for name, value in rules.items()]
    helper = Path(__file__).with_name("bat_paging_alias.rs").read_text()
    path.write_text(text.replace(marker, ".get_matches_from(expand_paging_aliases(args))")
                    + "\n" + "\n".join(definitions) + "\n" + helper)


def scenarios():
    # Explore both orders of each explicit mode with each documented spelling.
    spellings = [("-P",), ("--no-paging",), ("--no-pager",), ("-p",), ("--plain",),
                 ("-pp",), ("-p", "-p"), ("--plain", "--plain")]
    words = {(), *spellings}
    for mode in MODES:
        setting = ("--paging=" + mode,)
        words.add(setting)
        words.add(("-p", *setting, "--plain"))
        for short in spellings:
            words.update((short + setting, setting + short))
    cases = []
    for word in sorted(words, key=lambda w: (len(w), w)):
        # All CLI; split after the first option; all configuration.
        for split in sorted({0, min(1, len(word)), len(word)}):
            for tty in (False, True):
                cases.append((word, split, tty))
    return cases


def expected(word, tty):
    # Independent contract over two observable effects; no argument substitution.
    count, mode = 0, "auto"
    for flag in word:
        if flag in ("-p", "--plain", "-pp"):
            count += 2 if flag == "-pp" else 1
            if count == 2:
                mode = "never"
        elif flag in ("-P", "--no-pager", "--no-paging"):
            mode = "never"
        else:
            mode, = re.fullmatch(r"--paging=(auto|always|never)", flag).groups()
    return (mode == "always" or (mode == "auto" and tty), count > 0)


def output(binary, env, cwd, args, tty):
    cmd = [binary, *args, "--", "-p"]
    kwargs = dict(env=env, cwd=cwd, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
    if not tty:
        return subprocess.run(cmd, stdout=subprocess.PIPE, check=True, **kwargs).stdout
    master, slave = pty.openpty()
    try:
        # Outputs are at most one marker and one short line. Drain with the slave
        # still open: closing it first can discard unread bytes on macOS.
        os.set_blocking(master, False)
        subprocess.run(cmd, stdout=slave, check=True, **kwargs)
        parts = []
        while True:
            try:
                chunk = os.read(master, 4096)
            except BlockingIOError:
                break
            if not chunk:
                break
            parts.append(chunk)
        return b"".join(parts).replace(b"\r\n", b"\n")
    finally:
        os.close(slave)
        os.close(master)


def observe(binary, env, cwd, args):
    word, split, tty = args
    config = Path(env["BAT_CONFIG_PATH"])
    config.write_text("\n".join((*BASE_OPTIONS, *word[:split])) + "\n")
    data = output(binary, env, cwd, word[split:], tty)
    paged = data.startswith(MARKER)
    body = data.removeprefix(MARKER)
    if body != PAYLOAD and not re.fullmatch(rb" *1 " + re.escape(PAYLOAD), body):
        raise ValueError(f"unexpected pager or file body for {args}: {data!r}")
    return paged, body == PAYLOAD


def probe(binary, env, cwd, cases):
    passed = 0
    dimensions = dict(paging=0, style=0)
    observations = []
    for case in cases:
        actual = observe(binary, env, cwd, case)
        observations.append(actual)
        want = expected(case[0], case[2])
        passed += actual == want
        dimensions["paging"] += actual[0] != want[0]
        dimensions["style"] += actual[1] != want[1]
    # These lie outside the repair's domain. Detect disagreements with unconditional alias expansion.
    controls = {}
    for a, b in [(("-n", "-p"), ("-n", "--style=plain")),
                 (("-p", "--style=numbers"), ("--style=plain", "--style=numbers"))]:
        controls[" ".join(a)] = {"original": observe(binary, env, cwd, (a, 0, False)),
                                 "expanded": observe(binary, env, cwd, (b, 0, False))}
    # Each character records both measured effects for one entry of scenarios().
    encoded = "".join(str(2 * paging + plain) for paging, plain in observations)
    return dict(passed=passed, differences=dimensions, observations=encoded, outside_domain=controls)


def official_tests(project, task):
    names = set(task["PASS_TO_PASS"] + task["FAIL_TO_PASS"])
    result = subprocess.run(["cargo", "test", "--offline", "--locked", "--target-dir", project / "target",
                             "-j3", "--test", "integration_tests", "--", "--exact", "--test-threads=1",
                             *sorted(names)], cwd=project, capture_output=True, text=True)
    verdicts = dict(re.findall(r"^test (\w+) \.\.\. (ok|FAILED)$", result.stdout, re.M))
    if verdicts.keys() != names or bool(result.returncode) != ("FAILED" in verdicts.values()):
        raise RuntimeError("incomplete test run: " + result.stderr[-1800:] + result.stdout[-1000:])
    return {group: {"total": len(task[group]), "failed": sorted(n for n in task[group] if verdicts[n] == "FAILED")}
            for group in ("FAIL_TO_PASS", "PASS_TO_PASS")}


def probe_environment(work):
    pager = work / "probe-pager"
    pager.write_text("#!/bin/sh\nprintf 'pager started\\n'\ncat\n")
    pager.chmod(0o755)
    (work / "-p").write_bytes(PAYLOAD)
    config = work / "config"
    config.touch()
    return dict(PATH=os.defpath, HOME=str(work), BAT_CONFIG_PATH=str(config), TERM="xterm",
                BAT_PAGER=str(pager), LC_ALL="C")


def replay(root, task, sha, rules, fetch):
    key = task["instance_id"]
    trace = (root / (key + ".traj.json")).read_bytes()
    if hashlib.sha256(trace).hexdigest() != sha:
        raise ValueError("unexpected trace hash")
    submission = json.loads(trace)["info"]["submission"]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        project = work / "bat"
        extract(root, task["base_commit"], project, "bat")
        if fetch:
            subprocess.run(["cargo", "fetch", "--locked"], cwd=project, check=True)
        env = probe_environment(work)
        cases = scenarios()
        patch(project, task["test_patch"])
        binary = build(project)
        original = aliases(binary, env)
        if rules is not None and rules != original:
            raise ValueError("later help differs from the frozen declaration")
        result = {"revision": task["base_commit"], "rules": original, "states": {}}
        for name, delta in [("before", None), ("submitted", submission), ("upstream", task["patch"]),
                            ("from_help", None)]:
            if delta:
                patch(project, delta)
            if name == "from_help":
                install(project, original if rules is None else rules)
            if name != "before":
                binary = build(project)
            result["states"][name] = probe(binary, env, work, cases)
            result["states"][name]["official"] = official_tests(project, task)
            if delta:
                patch(project, delta, reverse=True)
        return result


def cost_screen(root, tasks, index):
    # Both lines of development are known, non-held-out changes. Only use
    # earlier patches for the file list available on entry to a later task.
    groups = {"paging": KEYS, "mapping": tuple("sharkdp__bat-" + n for n in ("1892", "2260", "2650"))}
    results = {}
    for label, keys in groups.items():
        prior = set()
        cases = {}
        for key in keys:
            task, public = tasks[key], index[key]
            product = set(re.findall(r"^\+\+\+ b/(src/\S+)$", task["patch"], re.M))
            blob = (root / (key + ".traj.json")).read_bytes()
            if hashlib.sha256(blob).hexdigest() != public["sha256"]:
                raise ValueError("unexpected trace hash")
            messages = json.loads(blob)["messages"]
            turns = [m for m in messages if m.get("usage")]
            prefix = turns[:public["inspection_calls"]]
            missing = missing_tool_calls(prefix, messages)
            matching = []
            for i, turn in enumerate(prefix):
                commands = [a["command"] for a in turn["extra"]["actions"]]
                if i not in missing and commands and all(any(
                    re.search(r"(?<![\w/])" + re.escape(file) + r"(?![\w/])", command)
                    for file in prior) for command in commands):
                    matching.append(i + 1)
            cases[key] = dict(product_files=sorted(product), seen_in_prior_patch=sorted(product & prior),
                              pre_edit_calls=len(prefix), pre_edit_reads_naming_prior_files=matching,
                              shared_input=public["shared_control"])
            prior |= product
        total = sum(case["shared_input"] for case in cases.values())
        first = cases[keys[0]]["shared_input"]
        results[label] = dict(cases=cases, total=total, first_change=first,
                              budget_if_followups_free_for_both=3 * first // 10)
    bat = [r for r in index.values() if r["id"].startswith("sharkdp__bat-")]
    results["bat_cohort"] = dict(n=len(bat), baseline=median(r["shared_control"] for r in bat),
                                 paging_free=median(0 if r["id"] in KEYS else r["shared_control"] for r in bat))
    return results


def run(root, fetch):
    tasks = {row["row"]["instance_id"]: row["row"] for row in json.loads((root / "bat-tasks.json").read_text())["rows"]}
    index = {r["id"]: r for r in json.loads((MEASUREMENTS / "maintenance-traces-gpt52.json").read_text())["cases"]}
    cases = scenarios()
    records = {}
    rules = None
    for key in KEYS:
        records[key] = replay(root, tasks[key], index[key]["sha256"], rules, fetch)
        rules = records[key]["rules"]
    return dict(total_cases=len(cases), records=records, cost_screen=cost_screen(root, tasks, index))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.root, args.fetch), indent=2, sort_keys=True))
