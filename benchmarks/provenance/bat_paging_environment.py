"""Replay bat's later environment option using its existing argument mapping table."""
import argparse
from itertools import product
import json
from pathlib import Path
import subprocess
import tempfile
from time import monotonic

from tree_sitter import Language, Parser
import tree_sitter_rust

from bat_layout_history import prepare
from bat_merge_observation import nodes
from bat_paging import BASE_OPTIONS, build, observe, probe_environment
from bat_paging_history import git

MERGED = "26111950b368f9ce5552284b5d923bc62568bc9b"
FLAG = "--paging"
VARIABLE = "BAT_PAGING"
VALUES = (None, "always", "never")


def find_table(project):
    parser = Parser(Language(tree_sitter_rust.language()))
    for path in sorted((project/"src").rglob("*.rs")):
        source = path.read_bytes()
        for node in nodes(parser.parse(source).root_node):
            if node.type != "array_expression" or node.has_error:
                continue
            rows = [child for child in node.named_children if child.type not in ("line_comment", "block_comment")]
            if len(rows) < 3:
                continue
            entries = []
            for row in rows:
                values = row.named_children
                if row.type != "tuple_expression" or len(values) != 2 or any(v.type != "string_literal" for v in values):
                    break
                flag, env = [json.loads(v.text) for v in values]
                if not flag.startswith("--") or env != "BAT_" + flag[2:].replace("-", "_").upper():
                    break
                entries.append((flag, env))
            if len(entries) == len(rows) and len(set(entries)) == len(entries):
                yield path, source, rows[0].start_byte, entries


def patch_mapping(project):
    tables = list(find_table(project))
    if len(tables) != 1:
        raise ValueError(("unresolved mapping declaration", [(str(p), rows) for p, _, _, rows in tables]))
    path, original, start, entries = tables[0]
    if any(flag == FLAG or env == VARIABLE for flag, env in entries):
        raise ValueError("mapping is already defined")
    indentation = original[original.rfind(b"\n", 0, start)+1:start]
    if indentation.strip():
        raise ValueError("missing dedicated table row")
    declaration = f'("{FLAG}", "{VARIABLE}"),\n'.encode() + indentation
    return path, original, original[:start] + declaration + original[start:], entries


def collect(product_binary, directory):
    directory.mkdir()
    env = probe_environment(directory)
    result = {}
    for config, opts, supplied, cli, tty in product(VALUES, VALUES, VALUES, VALUES, (False, True)):
        invoke_env = env.copy()
        if opts is not None:
            invoke_env["BAT_OPTS"] = " ".join((*BASE_OPTIONS, f"{FLAG}={opts}"))
        if supplied is not None:
            invoke_env[VARIABLE] = supplied
        config_args = [f"{FLAG}={config}"] if config is not None else []
        cli_args = [f"{FLAG}={cli}"] if cli is not None else []
        key = "/".join([config or "-", opts or "-", supplied or "-", cli or "-", "tty" if tty else "pipe"])
        result[key] = observe(product_binary, invoke_env, directory, (config_args+cli_args, len(config_args), tty))
    output = subprocess.check_output([product_binary, "--help"], env=env, cwd=directory)
    diagnostic = subprocess.run([product_binary, "--diagnostic"], env=dict(env, BAT_PAGING="never"), cwd=directory,
                                capture_output=True, timeout=10)
    return result, dict(help_mentions_variable=b"BAT_PAGING" in output,
                        diagnostic_status=diagnostic.returncode,
                        diagnostic_reports_value=b"BAT_PAGING" in diagnostic.stdout and
                        any(b"never" in line for line in diagnostic.stdout.splitlines() if b"BAT_PAGING" in line))


def experiment(repo, work, fetch):
    begin = git(repo, "rev-parse", MERGED + "^1")
    project = prepare(repo, work, begin, fetch)
    old, old_metadata = collect(build(project), work/"old")
    start = monotonic()
    path, original, candidate, entries = patch_mapping(project)
    placement = monotonic() - start
    try:
        path.write_bytes(candidate)
        proposed, proposed_metadata = collect(build(project), work/"proposed")
    finally:
        path.write_bytes(original)
    trial = monotonic() - start

    upstream = prepare(repo, work, MERGED, fetch)
    actual, upstream_metadata = collect(build(upstream), work/"upstream")
    return dict(parent=begin, merged=MERGED, path=str(path.relative_to(project)),
                table_before=entries, explicit_rule=[FLAG, VARIABLE], cases=len(old),
                key_order=["config", "BAT_OPTS", "env", "cli", "output"],
                changed={key: [old[key], actual[key]] for key in old if old[key] != actual[key]},
                mismatched={key: [proposed[key], actual[key]] for key in old if proposed[key] != actual[key]},
                metadata=dict(old=old_metadata, proposed=proposed_metadata, upstream=upstream_metadata),
                discovery_seconds=round(placement, 3), candidate_seconds=round(trial, 3))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mizume-bat-paging-env-") as temp:
        print(json.dumps(experiment(args.repository.resolve(), Path(temp).resolve(), args.fetch), indent=2))
