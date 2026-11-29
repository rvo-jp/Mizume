"""Continue two verified Git revisions with a new or conflicting write role."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shlex
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.output_transaction_scale import add_writer, build
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.support import call


def commit(root, graph, caption):
    git(root, "add", graph.name)
    git(root, "commit", "--quiet", "-m", caption)
    return git(root, "rev-parse", "HEAD").decode().strip()


def study(binary, writers):
    with TemporaryDirectory(prefix="output-policy-merge-") as temporary:
        root = Path(temporary)
        graph = root / "program.spg.json"
        entry, output, side, select, body, module = build(binary, graph, writers)
        run([binary, "track-ids", graph], check=True, capture_output=True, timeout=10)
        git(root, "init", "-b", "main", "--quiet")
        git(root, "config", "merge.mizume.driver", f"{shlex.quote(str(binary))} merge-driver %O %A %B %P")
        git(root, "config", "merge.mizume.recursive", "binary")
        (root / ".gitattributes").write_text("*.spg.json merge=mizume\n")
        git(root, "add", ".gitattributes")
        base = commit(root, graph, "Initial normal output")

        def deliver(name, edits=()):
            revision = json.loads(graph.read_bytes())["revision"]
            reply, row = call(binary, graph, "deliver", dict(
                revision=revision, edits=list(edits), output=name))
            assert not reply["isError"], row
            assert row["artifact"]["status"] == "published"

        deliver("protected", [dict(op="insert", node=dict(
            kind="requirement", retained=True, statement="Publish the same output only on success",
            targets=[entry], publish_output_on_success=output))])
        before_merge = commit(root, graph, "Publish only after successful completion")
        original = graph.read_bytes()
        original_artifact = sha256((root / "protected").read_bytes()).hexdigest()

        for name, destination in (("other-output", side), ("same-output", output)):
            git(root, "checkout", "--quiet", "-b", name, base)
            before = json.loads(graph.read_bytes())
            deliver(name, add_writer(before, body, module, select, destination, writers))
            commit(root, graph, f"Add {name} writer independently")

        git(root, "checkout", "--quiet", "main")
        rejected = run(["git", "merge", "--no-ff", "--no-edit", "other-output"],
                       cwd=root, capture_output=True, text=True, timeout=30)
        assert rejected.returncode == 1, rejected
        assert graph.read_bytes() == original
        assert git(root, "rev-parse", "HEAD").decode().strip() == before_merge
        assert sha256((root / "protected").read_bytes()).hexdigest() == original_artifact
        refusal = rejected.stderr + rejected.stdout
        assert "output_commit_invalid_path" in refusal and "first_call" in refusal, refusal
        git(root, "merge", "--abort")

        accepted = git(root, "merge", "--no-ff", "--no-edit", "same-output").decode()
        receipt, = (json.loads(row) for row in accepted.splitlines() if row.startswith("{"))
        merged = json.loads(graph.read_bytes())
        assert merged["nodes"][str(body)]["statements"][:writers] == json.loads(original)["nodes"][str(body)]["statements"]
        deliver("merged")
        destination = root / "destination"
        for index in range(writers + 1):
            for status in (0, 1):
                destination.write_bytes(b"previous")
                run_result = run([root / "merged", "destination", "side", str(index), str(status)],
                                 cwd=root, capture_output=True, timeout=5)
                assert run_result.returncode == status, run_result
                assert destination.read_bytes() == (b"previous" if status else str(index).encode())
                assert not (root / "side").exists()
        return dict(independent_writers=writers, independent_changes_verified=3,
                    other_output_refused=True, protected_snapshot_preserved=True,
                    imported_nodes=receipt["imported_nodes"],
                    renumbered_nodes=receipt["renumbered_nodes"],
                    native_checks=2 * (writers + 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("--writers", type=int, default=200)
    args = parser.parse_args()
    if not 1 <= args.writers <= 200:
        parser.error("use 1 to 200 writers")
    print(json.dumps(study(args.mizume.resolve(), args.writers), indent=2))


if __name__ == "__main__":
    main()
