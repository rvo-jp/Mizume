"""Merge two independent public line-ending revisions and grade one native release."""

import argparse
import hashlib
import json
from pathlib import Path
import shlex
from subprocess import run
import tarfile
from tempfile import TemporaryDirectory

from benchmarks.files.dos2unix.construct import CAP, LAST, Construction, initial, extend
from benchmarks.files.dos2unix.upstream import KEEP, measure, samples
from benchmarks.support import call, git


def project_commit(project, message):
    git(project, "add", "--", ".gitattributes", "program.spg.json")
    git(project, "commit", "--quiet", "-m", message)
    return git(project, "rev-parse", "HEAD").stdout.strip()


def tool(binary, project, *arguments, expect_success=True):
    result = run([binary, *arguments], cwd=project, capture_output=True, timeout=40)
    body = json.loads(result.stdout)
    assert (result.returncode == 0) == expect_success, (body, result.stderr)
    return body


def approved_baseline(binary, project):
    graph = project / "program.spg.json"
    base = initial(binary, graph)
    tool(binary, project, "track-ids", graph)
    git(project, "init", "-b", "main", "--quiet")
    merge_driver = f"{shlex.quote(str(binary))} merge-driver %O %A %B %P"
    git(project, "config", "merge.mizume.driver", merge_driver)
    git(project, "config", "merge.mizume.recursive", "binary")
    (project / ".gitattributes").write_text("*.spg.json merge=mizume\n")
    before = project_commit(project, "Establish public line counts and paired conversion")
    current = json.loads(graph.read_bytes())
    approval = Construction(current["revision"], current["next_id"])
    fields = base["report_fields"]
    requirement = approval.node("requirement", statement="Keep all approved public line counts",
        targets=[base["report"]], retained=True,
        preserve_result_from=dict(commit=before, domain=dict(
            direction="extend", accept=fields["accepted"], fields=[fields[name] for name in ("dos", "unix", "mac")]
        )))
    approval.e.commit(binary, graph)
    baseline = project_commit(project, "Retain the approved byte-report result")
    return base, requirement, baseline


def release(binary, project, filename, *, expect_success=True, baseline=None):
    extra = ["--base-commit", baseline] if baseline else []
    return tool(binary, project, "release-bundle", "program.spg.json", filename, *extra,
                expect_success=expect_success)


def extract(package, name, published):
    destination = package.parent / name
    with tarfile.open(package) as archive:
        archive.extractall(destination, filter="data")
    assert json.loads((destination / "mizume-release.json").read_text()) == published
    for item in published["artifacts"]:
        contents = (destination / item["path"]).read_bytes()
        assert hashlib.sha256(contents).hexdigest() == item["sha256"]
    return destination / "bin"


def upstream_binary(builds, version):
    return builds / version / "dos2unix" / "dos2unix"


def grade(programs, builds, directory):
    conducted = {}
    source, current, expected = (directory / name for name in ("input", "current", "reference"))
    for binary in sorted(programs.iterdir()):
        name = binary.name
        detail = name == "line-info-last"
        report = name in ("line-info", "line-info-last")
        strict = name == "line-rewrite-strict"
        control = upstream_binary(builds, "7.5.5" if strict else "7.5.2" if detail else "7.5.1")
        passed = 0
        for content in dict.fromkeys(samples()):
            source.write_bytes(content)
            current.write_bytes(KEEP)
            expected.write_bytes(KEEP)
            actual = measure(binary, ["input", "current"], directory)
            assert source.read_bytes() == content
            if report:
                args = ["-idume" if detail else "-idum", "input"]
                oracle = measure(control, args, directory)
                assert oracle.returncode == 0
                items = oracle.stdout.decode().split()[:-1]
                if detail:
                    items[-1] = str(LAST[items[-1]])
                wanted = "".join(item + "\n" for item in items).encode()
            else:
                args = ["--error-binary"] if strict else []
                oracle = measure(control, [*args, "-n", "input", "reference"], directory)
                wanted = expected.read_bytes()
            assert actual.returncode == oracle.returncode and current.read_bytes() == wanted, (
                name, content[:32].hex(), actual.returncode, oracle.returncode, current.read_bytes(), wanted)
            passed += 1
        source.write_bytes(b"x" * (CAP + 1))
        current.write_bytes(KEEP)
        oversized = measure(binary, ["input", "current"], directory)
        assert oversized.returncode == 65 and current.read_bytes() == KEEP
        conducted[name] = dict(compared=passed, limit_preserved_output=True)
    return conducted


def mutate_classifier(binary, graph, base):
    data = json.loads(graph.read_bytes())
    build = Construction(data["revision"], data["next_id"])
    classifier = data["nodes"][str(base["category"])]
    body = data["nodes"][str(classifier["body"])]
    classifier_value = body["statements"][0]
    incoming, = classifier["params"]
    branch = build.branch(build.op("equal", build.read(incoming), build.integer(ord("q"))), [
        build.set(classifier_value, build.integer(1))
    ])
    build.replace(classifier["body"], kind="block", statements=[*body["statements"], branch])
    build.e.commit(binary, graph)


def study(binary, builds):
    with TemporaryDirectory(prefix="dos2unix-release-") as temporary:
        root = Path(temporary)
        project = root / "project"
        project.mkdir()
        graph = project / "program.spg.json"
        base, protected, baseline = approved_baseline(binary, project)
        before = release(binary, project, "before.tar")
        assert before["verified_result_equivalence"] == [protected]
        initial_programs = extract(project / "before.tar", "initial", before)
        first_results = grade(initial_programs, builds, root)

        git(project, "branch", "strict")
        details = extend(binary, graph, base, detailed=True)
        project_commit(project, "Expose the final line ending")
        git(project, "checkout", "--quiet", "strict")
        strict = extend(binary, graph, base, strict=True)
        project_commit(project, "Expose a separate strict consumer command")
        git(project, "checkout", "--quiet", "main")
        merge = git(project, "merge", "--no-ff", "--no-edit", "strict").stdout
        final = release(binary, project, "after.tar", baseline=baseline)
        assert final["verified_result_equivalence"] == [protected]
        assert final["preservation"]["base_commit"] == baseline
        programs = extract(project / "after.tar", "final", final)
        final_results = grade(programs, builds, root)
        first_hashes = {item["name"]: item["sha256"] for item in before["artifacts"]}
        final_hashes = {item["name"]: item["sha256"] for item in final["artifacts"]}
        preserved = {name: final_hashes[name] == digest for name, digest in first_hashes.items()}

        git(project, "checkout", "--quiet", "-b", "lost-command")
        current = json.loads(graph.read_bytes())
        rename = Construction(current["revision"], current["next_id"])
        profile, = (item["profile"] for item in final["artifacts"] if item["name"] == "line-rewrite")
        rename.replace(profile, **dict(current["nodes"][str(profile)], name="line-rewrite-v3"))
        rename.e.commit(binary, graph)
        unchecked = release(binary, project, "renamed-without-baseline.tar")
        assert {item["name"] for item in unchecked["artifacts"]}.isdisjoint({"line-rewrite"})
        missing = release(binary, project, "renamed.tar", baseline=baseline, expect_success=False)
        assert missing["diagnostics"][0]["code"] == "release_preservation_needs_review", missing
        assert not (project / "renamed.tar").exists()
        project_commit(project, "Change an approved command name")
        git(project, "checkout", "--quiet", "main")

        git(project, "checkout", "--quiet", "-b", "bad-classifier")
        mutate_classifier(binary, graph, base)
        response, verified = call(binary, graph, "verify", {})
        assert not response["isError"]
        assert all(row["passed"] for row in verified["checks"])
        refused = release(binary, project, "deviates.tar", expect_success=False)
        codes = [row["code"] for row in refused["diagnostics"]]
        assert "result_equivalence_failed" in codes, refused
        assert not (project / "deviates.tar").exists()

        return dict(construction_edits=base["construction_edits"], add_terminal_info_edits=details,
                    add_strict_command_edits=strict, initial=before, final=final, git_merge=merge,
                    initial_grading=first_results, final_grading=final_results,
                    old_native_hashes_preserved=preserved,
                    native_checks_passed_with_regression=len(verified["checks"]),
                    withheld_release=refused, withheld_rename=missing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("upstream_builds", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(args.mizume.resolve(), args.upstream_builds.resolve()), indent=2))


if __name__ == "__main__":
    main()
