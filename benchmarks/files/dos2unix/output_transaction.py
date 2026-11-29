"""Adapt the strict dos2unix command to a compiler-enforced file output commit."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.files.dos2unix.bundle_study import extract, grade, release
from benchmarks.files.dos2unix.construct import CAP, Construction, initial, extend
from benchmarks.support import call


def add_premature_save(binary, path, base):
    current = json.loads(path.read_bytes())
    nodes = current["nodes"]
    rewrite = nodes[str(base["rewrite"])]
    _, destination, strict, _ = rewrite["params"]
    body = nodes[str(rewrite["body"])]
    condition = next(int(at) for at in body["statements"]
                     if nodes[str(at)].get("name") == "binary")
    contents = next(int(at) for at in body["statements"]
                    if nodes[str(at)].get("name") == "converted")

    # This faulty ordering reaches a save after deciding to return failure.
    fault = Construction(current["revision"], current["next_id"])
    active = fault.op("and", fault.read(strict), fault.read(condition))
    save = fault.node("save_bytes", buffer=contents, path=fault.read(destination))
    premature = fault.branch(active, [save])
    fault.replace(rewrite["body"], **dict(body, statements=[*body["statements"], premature]))
    fault.e.commit(binary, path)


def study(binary, builds):
    with TemporaryDirectory(prefix="dos2unix-output-") as temporary:
        project = Path(temporary)
        path = project / "program.spg.json"
        base = initial(binary, path)
        extend(binary, path, base, strict=True)
        add_premature_save(binary, path, base)
        old = release(binary, project, "premature.tar", expect_success=False)
        assert old["diagnostics"][0]["code"] == "acceptance_failed", old
        assert not (project / "premature.tar").exists()

        current = json.loads(path.read_bytes())
        note = Construction(current["revision"], current["next_id"])
        profile, executable = next((int(id), node) for id, node in current["nodes"].items()
                                   if node.get("kind") == "executable"
                                   and node.get("name") == "line-rewrite-strict")
        _, output = current["nodes"][str(executable["function"])]["params"]
        note.replace(profile, **dict(executable, publish_on_success=output))
        note.e.commit(binary, path)
        committed = release(binary, project, "staged.tar")
        assert any(item.get("publish_on_success") == output for item in committed["artifacts"])
        native = extract(project / "staged.tar", "published", committed)
        comparison = grade(native, builds, project)
        return dict(fault=old, followup_edits=1, release=committed, independent=comparison)


class DefaultEntry(Construction):
    def executable(self, name, source, destination, entry):
        self.e.requests.append(dict(op="set_entry", entry=entry))
        self.node("requirement", statement="Use the designated paths", retained=True, targets=[entry],
                  allowed_file_effects=[dict(effect="read", parameter=source),
                                        dict(effect="write", parameter=destination)],
                  file_read_limits=[dict(parameter=source, max_bytes=CAP)])
        return entry


def default_entry_study(binary, builds):
    with TemporaryDirectory(prefix="dos2unix-output-") as temporary:
        project = Path(temporary)
        path = project / "program.spg.json"
        build = DefaultEntry()
        base = build.base()
        name = "line-rewrite-strict"
        function, _ = build.convert(name, base["rewrite"], strict=True)
        build.node("module", name="line_endings", functions=[*base["members"], function],
                   exports=[function])
        build.e.commit(binary, path)
        add_premature_save(binary, path, base)

        failed, receipt = call(binary, path, "deliver", dict(revision=2, edits=[], output="premature"))
        assert failed["isError"] and receipt["diagnostics"][0]["code"] == "acceptance_failed"
        assert not (project / "premature").exists()
        current = json.loads(path.read_bytes())
        _, output = current["nodes"][str(function)]["params"]
        requirement = dict(kind="requirement", statement="Only publish after a successful command",
                           targets=[function], retained=True, publish_output_on_success=output)
        ok, checked = call(binary, path, "deliver", dict(revision=2, edits=[
            dict(op="insert", node=requirement)
        ], output=name))
        assert not ok["isError"], checked
        binaries = project / "bin"
        binaries.mkdir()
        (project / name).rename(binaries / name)
        checked["artifact"]["output"] = name
        return dict(fault=receipt, followup_edits=1, release=checked,
                    independent=grade(binaries, builds, project))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("upstream_builds", type=Path)
    parser.add_argument("--default-entry", action="store_true")
    args = parser.parse_args()
    evaluate = default_entry_study if args.default_entry else study
    print(json.dumps(evaluate(args.mizume.resolve(), args.upstream_builds.resolve()), indent=2))


if __name__ == "__main__":
    main()
