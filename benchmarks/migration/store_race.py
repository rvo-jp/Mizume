"""Measure a controlled external update between the Store's check and rename."""
from argparse import ArgumentParser
import fcntl
import json
import os
from platform import machine, system
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from benchmarks.migration.concurrent_git import git
from benchmarks.migration.test_release_probe import initialized_executable


def branches(binary, root):
    root.mkdir()
    project = initialized_executable(binary, root)
    git(root, "init", "--quiet", "--initial-branch=base")
    git(root, "add", project.name)
    git(root, "commit", "--quiet", "-m", "Base has exit 17")
    original = project.read_bytes()
    git(root, "switch", "--quiet", "-c", "other")
    changed = json.loads(original)
    result = str(changed["nodes"][str(changed["entry"])]["result"])
    changed["nodes"][result]["value"] = 23
    criteria = [node for node in changed["nodes"].values() if node["kind"] == "requirement"]
    assert len(criteria) == 1
    criteria[0]["exit_code"] = 23
    project.write_text(json.dumps(changed, indent=2) + "\n")
    git(root, "commit", "--quiet", "-am", "Other snapshot has exit 23 at the same revision")
    alternate = project.read_bytes()
    git(root, "switch", "--quiet", "base")
    assert project.read_bytes() == original
    return project, original, alternate, result


def experiment(binary, folder, operation, guard, *, isolated=False):
    project, before, alternate, result = branches(binary, folder)
    change = dict(kind="requirement", statement="Observe another exit 17 invocation",
                  targets=[json.loads(before)["entry"]], exit_code=17)
    request = dict(revision=1, edits=[dict(op="insert", node=change)])
    barrier = folder / "barrier"
    barrier.mkdir()
    root = folder
    active = project
    if isolated:
        root = folder.with_name(folder.name + "-other")
        git(folder, "worktree", "add", "--quiet", root, "other")
        active = root / project.name
        assert active.read_bytes() == alternate
    if operation == "apply":
        diff = git(root, "diff", "base", "other", "--", project.name).stdout
        (root / "external.patch").write_text(diff)

    environment = {**os.environ, "MIZUME_STORE_TEST_BARRIER": str(barrier)}
    args = [binary, "call", project, "apply", json.dumps(request)]
    with subprocess.Popen(args, cwd=folder, env=environment, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as child:
        try:
            deadline = monotonic() + 5
            while not (barrier / "ready").exists():
                if child.poll() is not None or monotonic() > deadline:
                    raise ValueError("the instrumented Store never reached the save barrier")
                sleep(0.01)
            observed = active.read_bytes()
            lock = folder / ".git" / "index.lock"
            if guard == "git":
                lock.touch(exist_ok=False)
            if guard == "mizume":
                with (folder / ".mizume.lock").open("rb") as shared:
                    try:
                        fcntl.flock(shared, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        outside_status = "project_busy"
                    else:
                        raise ValueError("the external writer did not see the active session lock")
            elif operation == "switch":
                outside_status = git(root, "switch", "--quiet", "other", check=False).returncode
            elif operation == "restore":
                reference = "base" if isolated else "other"
                outside_status = git(root, "restore", f"--source={reference}", "--worktree",
                                     "--", project.name, check=False).returncode
            elif operation == "apply":
                outside_status = git(root, "apply", "external.patch", check=False).returncode
            elif operation == "write":
                unsaved = json.loads(alternate)
                unsaved["nodes"][result]["value"] = 29
                criteria = [node for node in unsaved["nodes"].values() if node["kind"] == "requirement"]
                criteria[0]["exit_code"] = 29
                active.write_text(json.dumps(unsaved, indent=2) + "\n")
                outside_status = 0
            else:
                raise ValueError(operation)
            if guard == "git":
                lock.unlink()
            written = active.read_bytes()
            (barrier / "continue").touch()
            out, error = child.communicate(timeout=8)
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
    if child.returncode or "revision" not in (body := json.loads(out)):
        raise ValueError((out, error))
    snapshot = json.loads(project.read_bytes())
    assert body["revision"] == snapshot["revision"] == 2
    assert snapshot["nodes"][str(json.loads(before)["next_id"])] == change
    value = snapshot["nodes"][result]["value"]
    assert value == 17
    external_changed = written != observed
    retained = active.read_bytes() == written if external_changed else None
    return dict(operation=operation, guard=guard, isolated=isolated,
                external_status=outside_status, external_changed=external_changed,
                external_update_retained=retained,
                committed_revision=snapshot["revision"], committed_exit_value=value)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--repetitions", type=int, default=3)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        conditions = [
            ("switch", "none", False),
            ("restore", "none", False),
            ("write", "none", False),
            ("switch", "git", False),
            ("restore", "git", False),
            ("apply", "git", False),
            ("restore", "mizume", False),
            ("restore", "none", True),
        ]
        cases = []
        for index, (command, guard, isolated) in enumerate(conditions):
            rows = [experiment(args.binary.resolve(), root / f"case-{index}-{trial}",
                               command, guard, isolated=isolated) for trial in range(args.repetitions)]
            if not all(row == rows[0] for row in rows):
                raise ValueError(("inconsistent barrier results", rows))
            cases.append(rows[0])
    version = subprocess.check_output(["git", "--version"], text=True).strip()
    print(json.dumps(dict(host=f"{system()} {machine()}", git=version, repetitions=args.repetitions, cases=cases),
                     indent=2))


if __name__ == "__main__":
    main()
