"""Check which absent argument positions actually changed across two bat parser migrations."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile

from bat_layout_history import prepare
from bat_observer_source import declarations
from bat_paging import build, observe, probe_environment
from bat_paging_history import git
from bat_position_contract import APP

CHANGES = ("50bb924ee30582cfc8456f018f0853c6af4537ec", "3d398b35c35f1405690c96c87908009352f434cb")


def sample(project):
    ids = sorted({key for _, key, _, _ in declarations(project)})
    if not ids or not all(re.fullmatch(r"[\w-]+", k) for k in ids):
        raise ValueError("unexpected argument identifier")
    path = project / APP
    original = path.read_text()
    anchor = "        let style_components = self.style_components()?;"
    if original.count(anchor) != 1:
        raise ValueError("unknown consumer")
    probe = ("        let keys = [" + ", ".join(map(json.dumps, ids)) + "];\n" + '''
        let positions = keys.iter().filter(|key| self.matches.try_contains_id(**key).is_ok())
            .map(|key| format!("{}:{}", key, self.matches.indices_of(*key)
                .and_then(|it| it.max()).is_some()))
            .collect::<Vec<_>>().join(",");
        std::fs::write(std::env::var_os("COCTRA_ARG_IDS").unwrap(), positions).unwrap();
''')
    path.write_text(original.replace(anchor, probe + anchor))
    try:
        binary = build(project)
        side = project / "arg_positions"
        env = dict(probe_environment(project), COCTRA_ARG_IDS=str(side))
        records = {}
        for word in ((), ("-pp",), ("-P",), ("--paging=auto",)):
            side.unlink(missing_ok=True)
            output = observe(binary, env, project, (word, 0, False))
            values = dict(pair.split(":") for pair in side.read_text().split(","))
            if not set(values.values()) <= {"true", "false"}:
                raise ValueError("invalid position evidence")
            records[word] = (values, output)
        return sha256((project/"Cargo.lock").read_bytes()).hexdigest(), records
    finally:
        path.write_text(original)


def compare(repo, work, fetch):
    result = []
    for commit in CHANGES:
        parent = git(repo, "rev-parse", commit + "^1")
        # Within each pair the dependency lock must be identical.
        projects = [prepare(repo, work, rev, fetch) for rev in (parent, commit)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            (old_lock, before), (new_lock, after) = pool.map(sample, projects)
        if old_lock != new_lock:
            raise ValueError("different locked parser")
        rows = []
        for word, (old, old_output) in before.items():
            new, new_output = after[word]
            if set(old) != set(new):
                raise ValueError("available runtime ids changed")
            rows.append(dict(args=list(word), ids=len(old), added=sorted(k for k in old if old[k]=="false" and new[k]=="true"),
                             removed=sorted(k for k in old if old[k]=="true" and new[k]=="false"),
                             output_before=old_output, output_after=new_output))
        result.append(dict(parent=parent, commit=commit, lock=old_lock, observations=rows))
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repo", type=Path)
    cli.add_argument("--fetch", action="store_true")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        repo = args.repo.resolve()
        work = Path(tmp)
        print(json.dumps(compare(repo, work, args.fetch), indent=2, sort_keys=True))
