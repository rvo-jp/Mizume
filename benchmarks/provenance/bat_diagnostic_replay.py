"""Validate rustc's proposed edit for a published bat candidate and inspect its configuration scope."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from maintenance_ci import MEASUREMENTS
from native_source import extract, patch

KEY = "sharkdp__bat-1892"
OLD_PROBE = r'''
use bat::{assets::HighlightingAssets, MappingTarget, SyntaxMapping};
fn main() {
    let assets = HighlightingAssets::from_binary();
    let mut a = SyntaxMapping::empty();
    let mut b = SyntaxMapping::empty();
    a.insert("*.scope", MappingTarget::MapTo("JSON")).unwrap();
    println!("{}", assets.get_syntax_for_path("file.scope", &a).unwrap().syntax.name);
    b.insert("*.scope", MappingTarget::MapTo("Python")).unwrap();
    for mapping in &[&a, &b] {
        println!("{}", assets.get_syntax_for_path("file.scope", mapping).unwrap().syntax.name);
    }
}
'''
PROBE = r'''
use bat::{assets::HighlightingAssets, SyntaxMapping};
fn configure(suffix: &'static str) -> SyntaxMapping<'static> {
    let mut mapping = SyntaxMapping::empty();
    CONFIGURE
    mapping
}
fn observe(assets: &HighlightingAssets, mapping: &SyntaxMapping) {
    for path in &["x.json", "x.json.first", "x.json.second"] {
        match assets.get_syntax_for_path(path, mapping) {
            Ok(value) => println!("{}", value.syntax.name),
            Err(bat::error::Error::UndetectedSyntax(_)) => println!("undetected"),
            Err(other) => panic!("unexpected lookup failure: {}", other),
        }
    }
}
fn main() {
    let assets = HighlightingAssets::from_binary();
    let a = configure(".first");
    observe(&assets, &a);
    let b = configure(".second");
    observe(&assets, &a);
    observe(&assets, &b);
}
'''


def cargo(project, action, *args):
    return subprocess.run(["cargo", action, "--offline", "--locked", "--target-dir", project / "target",
                           "-j2", *args], cwd=project,
                          capture_output=True, text=True)


def ensure(result):
    if result.returncode:
        raise RuntimeError(result.stderr[-3500:] + result.stdout[-1500:])


def example(project, name, code):
    path = project / "examples" / (name + ".rs")
    path.parent.mkdir(exist_ok=True)
    path.write_text(code)
    sample = cargo(project, "run", "--quiet", "--example", name)
    ensure(sample)
    return sample.stdout.splitlines()


def repair(project):
    check = cargo(project, "check", "--bin", "bat", "--message-format=json")
    messages = [json.loads(line) for line in check.stdout.splitlines()]
    errors = [item["message"] for item in messages if item.get("message", {}).get("level") == "error"]
    if check.returncode == 0 or len(errors) != 1 or errors[0]["code"]["code"] != "E0283":
        raise RuntimeError("expected the recorded type-inference error: " + check.stderr[-1000:])
    spans = [span for child in errors[0]["children"] for span in child["spans"]
             if span["suggested_replacement"] is not None]
    span, = spans
    path = project / span["file_name"]
    if not path.resolve().is_relative_to(project) or not path.is_file():
        raise ValueError("suggested edit lies outside the candidate")
    data = path.read_bytes()
    start, end = span["byte_start"], span["byte_end"]
    if not 0 <= start <= end <= len(data):
        raise ValueError("invalid diagnostic span")
    path.write_bytes(data[:start] + span["suggested_replacement"].encode() + data[end:])
    ensure(cargo(project, "check", "--bin", "bat"))
    return dict(code=errors[0]["code"]["code"], applicability=span["suggestion_applicability"],
                path=span["file_name"], byte_range=[start, end], replacement=span["suggested_replacement"])


def check_config_file(project):
    # Exercise the configuration-file interface in the actual issue, including two
    # repeated values, rather than relying only on the CLI flag in the added test.
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        env = {k: v for k, v in os.environ.items() if not k.startswith("BAT_")}
        config = tmp / "config"
        config.write_text('--ignored-suffix ".first"\n--ignored-suffix ".second"\n')
        env.update(BAT_CONFIG_PATH=str(config), BAT_CACHE_PATH=str(tmp / "cache"), BAT_THEME="Monokai Extended")
        binary = project / "target/debug/bat"
        outputs = {}
        for suffix in ("", ".first", ".second", ".unknown"):
            file = tmp / ("sample.json" + suffix)
            file.write_text('{"test": "value"}\n')
            outputs[suffix] = subprocess.check_output([binary, "--color=always", "--paging=never", "--plain", file],
                                                      cwd=tmp, env=env)
    if outputs[""] == outputs[".unknown"]:
        raise ValueError("fixture cannot distinguish JSON from plain text")
    return dict(config_matches_json={k: v == outputs[""] for k, v in outputs.items()},
                json_sha256=hashlib.sha256(outputs[""]).hexdigest())


def grade(project, task, implementation):
    patch(project, task["test_patch"])
    test = cargo(project, "test", "--test", "integration_tests", "ignored_suffix_arg", "--", "--exact")
    ensure(test)
    if "test ignored_suffix_arg ... ok" not in test.stdout:
        raise ValueError("the requested integration test did not run")
    config_op = ('mapping.insert_ignored_suffix(suffix);' if implementation == "upstream"
                 else 'bat::assets::set_custom_ignored_suffixes([suffix]);')
    values = example(project, "configuration_scope", PROBE.replace("CONFIGURE", config_op))
    if len(values) != 9 or any(values[i] != "JSON" for i in (0, 3, 6)):
        raise ValueError(f"unexpected lookup fixture: {values}")
    return dict(integration_test="passed", **check_config_file(project),
                lookup=dict(first_initial=values[:3], first_after_second=values[3:6], second=values[6:]))


def report(root, fetch):
    task, = [row["row"] for row in json.loads((root / "bat-tasks.json").read_text())["rows"]
             if row["row"]["instance_id"] == KEY]
    trace = (root / (KEY + ".traj.json")).read_bytes()
    index = json.loads((MEASUREMENTS / "maintenance-traces-gpt52.json").read_text())
    if hashlib.sha256(trace).hexdigest() != next(r["sha256"] for r in index["cases"] if r["id"] == KEY):
        raise ValueError("unexpected public trace")
    candidate = json.loads(trace)["info"]["submission"]
    result = dict(base_commit=task["base_commit"])
    for label, delta in (("base", None), ("candidate", candidate), ("upstream", task["patch"])):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve() / "bat"
            extract(root, task["base_commit"], project, archive_project="bat")
            if label == "base" and fetch:
                subprocess.run(["cargo", "fetch", "--locked"], cwd=project, check=True)
            if delta:
                patch(project, delta)
            if label == "candidate":
                result["suggestion"] = repair(project)
            outcome = grade(project, task, label) if delta else {}
            outcome["existing_mapping"] = example(project, "existing_mapping", OLD_PROBE)
            result[label] = outcome
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--fetch", action="store_true", help="fetch the archived lockfile's dependencies first")
    args = cli.parse_args()
    print(json.dumps(report(args.root, args.fetch), indent=2, sort_keys=True))
