"""Replay the production WAVE edits from the public v0.2.0 baseline."""

from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.support import ROOT, call, git


BASE = "v0.2.0"
MODULE = "wave_speakers"


def approved_history(compiler, directory, fixture):
    component = ROOT / "apps" / fixture["app"] / fixture["component"]
    historical = git(ROOT, "show", f"{BASE}:{component.relative_to(ROOT)}").stdout
    (directory / component.name).write_text(historical)
    for dependency in json.loads(historical)["dependencies"]:
        name = dependency["source"]["snapshot"]
        contents = git(ROOT, "show", f"{BASE}:stdlib/{name}").stdout
        (directory / name).write_text(contents)
    graph = directory / "product.spg.json"
    baseline_name = fixture["app"]
    reply, report = call(compiler, graph, "deliver", dict(revision=0, output=baseline_name,
        edits=[dict(op="assemble_component", component=component.name)]))
    if reply["isError"]:
        raise ValueError(report)
    original = graph.read_bytes()
    assert sha256(original).hexdigest() == fixture["baseline_sha256"]
    git(directory, "init", "--quiet", "-b", "main")
    git(directory, "add", graph.name)
    git(directory, "commit", "--quiet", "-m", "Record the passing public baseline")
    baseline = git(directory, "rev-parse", "HEAD").stdout.strip()
    revision = json.loads(original)["revision"]
    reply, report = call(compiler, graph, "apply", dict(revision=revision, edits=fixture["plan_edits"]))
    if reply["isError"]:
        raise ValueError(report)
    git(directory, "commit", "--quiet", "-am", "Approve the independent observations")
    plan = git(directory, "rev-parse", "HEAD").stdout.strip()
    graph.write_bytes(original)
    policy = directory / "policy.json"
    policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=baseline,
        plan_from=plan, revise_requirements=fixture["revised"])))
    return graph, policy, original, revision


def pin(compiler, path):
    reply, result = call(compiler, path, "overview", dict(view="module_pin", module=MODULE))
    if reply["isError"]:
        raise ValueError(result)
    return dict(snapshot=path.name, scope=result["scope"], sha256=result["sha256"])


def run_release(older, compiler, fixture, directory):
    graph, policy, original, revision = approved_history(older, directory, fixture)
    baseline_binary = (directory / fixture["app"]).read_bytes()
    current = directory / "pcm.spg.json"
    copyfile(ROOT / "stdlib/pcm.spg.json", current)
    swapped = directory / "swapped.spg.json"
    altered = json.loads(current.read_bytes())
    positions = {n["name"]: n for n in altered["nodes"].values()
                 if n["kind"] == "choice_variant" and n["name"] in ("rear", "side")}
    positions["rear"]["code"], positions["side"]["code"] = positions["side"]["code"], positions["rear"]["code"]
    swapped.write_text(json.dumps(altered))
    load = dict(op="import_module", module=MODULE, **pin(compiler, current))
    load_swapped = dict(op="import_module", module=MODULE, **pin(compiler, swapped))
    observations = fixture["plan_edits"]
    assert sum(edit["op"] == "insert" for edit in observations) == fixture["fresh_requirements"]
    production = fixture["implementation"]
    coherent = deepcopy(observations)
    is_writer = "writer_control" in fixture
    if is_writer:
        wrong = deepcopy(production)
        variant_swap = fixture["writer_control"]["variant_swap"]
        for idx in fixture["writer_control"]["variant_indices"]:
            choice = wrong[idx]["node"]
            choice["variant"] = variant_swap[str(choice["variant"])]
        for edit in coherent[4:6]:
            audio = edit["node"]["files"]["expect"]["output"]
            mask = int.from_bytes(bytes(audio[40:44]), "little")
            other = {0x3f: 0x60f, 0x60f: 0x3f}[mask]
            audio[40:44] = list(other.to_bytes(4, "little"))
    else:
        wrong = production
        for edit in coherent[2:4]:
            channel = edit["node"]["streams"]["stdout"]
            name = json.loads(channel)["layout"]
            edit["node"]["streams"]["stdout"] = (
                '{"layout":"' + {"rear": "side", "side": "rear"}[name] + '"}\n'
            )

    wrong_import = load if is_writer else load_swapped
    tests = [
        ("unchanged", observations),
        ("swapped", [*observations, wrong_import, *wrong]),
        ("coherent", [*coherent, wrong_import, *wrong]),
        ("published", [*observations, load, *production]),
    ]
    diagnostics = {}
    for output, edits in tests:
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
            reply, report = call(compiler, graph, "deliver", dict(revision=revision, edits=edits, output=output))
        target = directory / output
        assert (directory / fixture["app"]).read_bytes() == baseline_binary
        if output != "published":
            assert reply["isError"] and not target.exists() and graph.read_bytes() == original, report
            diagnostics[output] = [item["code"] for item in report["diagnostics"]]
        else:
            assert not reply["isError"] and target.is_file(), report
            assert len(report["verified_requirements"]) == fixture["verified"], report
            assert sha256(graph.read_bytes()).hexdigest() == fixture["candidate_sha256"], report
    assert set(diagnostics["unchanged"]) == {"acceptance_failed"}, diagnostics
    assert diagnostics["swapped"] == ["acceptance_failed"] * 2, diagnostics
    assert diagnostics["coherent"] == ["planned_requirements_unmet"], diagnostics
    saved = graph.read_bytes()
    incompatible = dict(op="update_module", module=MODULE,
                        **{"from": pin(compiler, current), "to": pin(compiler, swapped)})
    reply, denied = call(compiler, graph, "apply", dict(revision=json.loads(saved)["revision"], edits=[incompatible]))
    assert reply["isError"] and graph.read_bytes() == saved, denied
    assert [d["code"] for d in denied["diagnostics"]] == ["module_api_changed"], denied
    return dict(verified=fixture["verified"], preservation=report["preservation"]["checks"],
                diagnostics=diagnostics, incompatible_update="module_api_changed",
                baseline_sha256=fixture["baseline_sha256"], candidate_sha256=fixture["candidate_sha256"])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("v02", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp, patch.dict(os.environ):
        os.environ.pop("MIZUME_RELEASE_POLICY", None)
        root = Path(temp).resolve()
        results = {}
        for case in ("wav-layout", "wav-wrap"):
            directory = root / case
            directory.mkdir()
            fixture = json.loads((Path(__file__).with_name("wave_release") / f"{case}.json").read_bytes())
            results[case] = run_release(args.v02.resolve(), args.candidate.resolve(), fixture, directory)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
