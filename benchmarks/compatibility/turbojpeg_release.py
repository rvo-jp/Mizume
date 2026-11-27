"""Select and publish a TurboJPEG handle policy using an approved output probe."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.turbojpeg_mode_state import POLICIES, RELEASES, build
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.literal_repair_replay import call


VERSIONS = ("3.0.0", "3.1.0")
BRIDGE = Path(__file__).with_name("turbojpeg_release_bridge.c")
PROBE = Path(__file__).with_name("turbojpeg_release_probe.c")
BYTE_TYPES = ["const_u8_bytes", "mutable_u8_bytes"]
ARCHIVE_NAME = "TurboJPEG"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def bind_archive(upstream, include, assets, *, geometry=()):
    directory = upstream.parent
    shim = directory / "adapter.o"
    combined = directory / "adapter.a"
    command(["clang", "-std=c17", "-O2", "-fPIC", "-Wall", "-Wextra", "-Werror", "-I", include,
             *geometry, "-c", BRIDGE, "-o", shim], directory)
    if LINUX:
        instructions = f"create {combined.name}\naddlib {upstream.name}\naddmod {shim.name}\nsave\nend\n"
        command(["ar", "-M"], directory, stdin=instructions.encode())
    else:
        command(["libtool", "-static", "-D", "-o", combined, shim, upstream], directory)
    name = assets / f"{digest(combined)}.a"
    combined.rename(name)
    return name


def program(binary, graph, archive):
    e = GraphEdits()
    dependency = e.node("native_archive", name=ARCHIVE_NAME, sha256=archive)
    resource = e.node("c_resource", c_tag="image_encoder", acquire="image_encoder_open",
                      release="image_encoder_close", archive={"dependency": dependency})
    imported = e.node("c_import", symbol="image_encoder_step",
                      signature=dict(params=["i32"] * 4 + BYTE_TYPES, returns="i32"),
                      borrow=dict(resource=resource, argument=0))
    count, *integers = e.parameters(("count", "first", "second", "third", "fourth", "width", "height"))
    *modes, width, height = integers
    source = e.node("parameter", name="input", ty="byte_view")
    output = e.node("parameter", name="output", ty="byte_output")
    # Read the four fixed slots without heap allocation inside the library.
    index, *slots = e.parameters(("index", "first", "second", "third", "fourth"))
    selected = e.node("let", name="selected", ty="i32", value=e.integer(0))
    read_mode = [selected]
    for position, slot in enumerate(slots):
        assign = e.node("set", binding=selected, value=e.read(slot))
        read_mode.append(e.node("if", condition=e.binary("equal", e.read(index), e.integer(position)),
                                then_block=e.node("block", statements=[assign]),
                                else_block=e.node("block", statements=[])))
    mode_at = e.node("function", name="mode_at", params=[index, *slots], returns="i32", result=e.read(selected),
                     body=e.node("block", statements=read_mode))
    status = e.node("let", name="status", ty="i32", value=e.integer(0))
    cursor = e.node("let", name="cursor", ty="i32", value=e.integer(0))
    split_policy = e.integer(POLICIES.index("recreate_on_disable"))
    policy = e.node("let", name="split_policy", ty="i32", value=split_policy)
    invalid = e.binary("or", e.binary("less_than", e.read(count), e.integer(0)),
                      e.binary("less_than", e.integer(4), e.read(count)))
    invalid_block = e.node("block", statements=[e.node("set", binding=status, value=e.integer(-9))])
    check_count = e.node("if", condition=invalid, then_block=invalid_block, else_block=e.node("block", statements=[]))

    def at(index):
        return e.node("call", function=mode_at, args=[index, *(e.read(mode) for mode in modes)])

    def increment(local):
        return e.node("set", binding=local, value=e.binary("add", e.read(local), e.integer(1)))

    def before(limit):
        return e.binary("and", e.binary("less_than", e.read(cursor), e.read(limit)),
                        e.binary("equal", e.read(status), e.integer(0)))

    end = e.node("let", name="end", ty="i32", value=e.binary("add", e.read(cursor), e.integer(1)))
    unchanged = e.binary("equal", at(e.binary("subtract", e.read(end), e.integer(1))), at(e.read(end)))
    enabling = e.binary("and", e.binary("equal", e.read(policy), e.integer(1)),
                        e.binary("equal", at(e.read(end)), e.integer(1)))
    can_extend = e.binary("or", e.binary("equal", e.read(policy), e.integer(0)), e.binary("or", unchanged, enabling))
    extend = e.node("while", condition=e.binary("and", e.binary("less_than", e.read(end), e.read(count)), can_extend),
                    body=e.node("block", statements=[increment(end)]))
    scope = e.next_id
    e.node("with_c_resource", resource=resource, body=scope + 1, on_unavailable=scope + 2)
    scoped_body = e.node("block", statements=[])
    failed = e.node("block", statements=[])
    error = e.node("set", binding=status, value=e.integer(-1))
    e.requests.append(dict(op="replace", id=failed, node=dict(kind="block", statements=[error])))
    step = e.node("unsafe_c_call", **{"import": imported, "scope": scope,
                                     "args": [e.read(cursor), at(e.read(cursor)), e.read(width), e.read(height),
                                              e.read(source), e.read(output)]})
    consume = e.node("while", condition=before(end),
                     body=e.node("block", statements=[e.node("set", binding=status, value=step), increment(cursor)]))
    e.requests.append(dict(op="replace", id=scoped_body, node=dict(kind="block", statements=[consume])))
    loop = e.node("while", condition=before(count), body=e.node("block", statements=[end, extend, scope]))
    params = [count, *integers, source, output]
    body = e.node("block", statements=[status, cursor, policy, check_count, loop])
    function = e.node("function", name="encode_series", params=params, returns="i32", body=body, result=e.read(status))
    boundary = e.node("c_export", symbol="encode_series", function=function,
                      signature=dict(params=["i32"] * (len(integers) + 1) + BYTE_TYPES, returns="i32"))
    e.node("module", name="images", functions=[mode_at, function], exports=[function])
    e.node("requirement", statement="An empty series has no output", targets=[boundary],
           inputs=[0, 0, 0, 0, 0, 7, 5, [], {"output": {"initial": [], "expected": []}}],
           expected_result=0, retained=True)
    e.commit(binary, graph)
    return dependency, split_policy


def preview(binary, graph, request):
    reply, report = call(binary, graph, "deliver", dict(request, dry_run=True))
    if reply["isError"]:
        issue, = report["diagnostics"]
        if issue["code"] != "release_probe_failed" or issue["release_probe_execution"]["code"] != 19:
            raise ValueError("unexpected failure from preview", report)
        return dict(rejected=issue["code"], metrics=issue["release_probe_metrics"])
    if report["artifact"]["status"] != "verified":
        raise ValueError("expected a preflight", report)
    return dict(preflight_sha256=report["preflight_sha256"], artifact_sha256=report["artifact"]["sha256"],
                metrics=report["native_probe"]["metrics"])


def compile_control(language, index, archive, artifact):
    root = artifact.parent
    extension = {"cpp": "cpp", "rust": "rs"}[language]
    source = BRIDGE.with_name(f"turbojpeg_release_control.{extension}")
    if language == "cpp":
        command(["clang++", "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS,
                 f"-DENCODER_POLICY={index}", source, archive, "-o", artifact], root)
    else:
        command(["rustc", "--edition=2024", "--crate-type=cdylib", "-O", source,
                 "-C", f"link-arg={archive}", "-o", artifact], root,
                env={**os.environ, "MIZUME_BENCHMARK_JPEG_POLICY": str(index)})


def controls(root, archive, probe, trials):
    root.mkdir()
    result = {}
    for language in ("cpp", "rust"):
        observed = {}
        for index, policy in enumerate(POLICIES):
            artifact = root / library_name(f"{language}-{policy}")
            compile_control(language, index, archive, artifact)
            report = root / f"{language}-{policy}.json"
            checked = subprocess.run([probe, artifact, report], cwd=root, timeout=90, capture_output=True)
            expected = trials[policy]
            if checked.returncode != (19 if "rejected" in expected else 0):
                raise ValueError("the source candidate failed in a different way", language, policy, checked.stderr)
            metrics = json.loads(report.read_text())
            if metrics != expected["metrics"]:
                raise ValueError("the source candidate differs from the Mizume observation", language, policy, metrics)
            observed[policy] = dict(eligible=checked.returncode == 0, metrics=metrics, artifact_sha256=digest(artifact))
        chosen = min((policy for policy in POLICIES if observed[policy]["eligible"]),
                     key=lambda policy: observed[policy]["metrics"]["encoder_acquisitions"])
        result[language] = dict(selected=chosen, trials=observed)
    return result


def select_release(binary, graph, revision, output, requests):
    selection = dict(metric="encoder_acquisitions", candidates=[
        dict(name=name, edits=request["edits"]) for name, request in requests.items()
    ])
    reply, selected = call(binary, graph, "deliver", dict(
        revision=revision, output=output, edits=[], selection=selection))
    if reply["isError"] or selected["artifact"]["status"] != "published":
        raise ValueError("selection must publish the unique eligible winner", selected)
    result = selected["release_selection"]
    trials = {
        row["name"]: dict(metrics=row["metrics"],
                          **({"rejected": "release_probe_failed"} if row["status"] == "rejected" else {}))
        for row in result["candidates"]
    }
    chosen = result["selected"]
    expected = dict(metrics=trials[chosen]["metrics"], artifact_sha256=selected["artifact"]["sha256"])
    if result["value"] != expected["metrics"]["encoder_acquisitions"]:
        raise ValueError("the winning metric must belong to the published bytes", selected)
    return trials, chosen, expected, selected


def experiment(binary, root, builds, *, one_request=False):
    assets = root / "archives"
    assets.mkdir()
    archives = {version: bind_archive(*built, assets) for version, built in builds.items()}
    decoder, include = builds["3.1.0"]
    probe = root / "probe"
    command(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", include,
             PROBE, decoder, *(["-ldl"] if LINUX else []), "-o", probe], root)
    project = root / "project"
    project.mkdir()
    graph = project / "encoder.spg.json"
    policy = root / "release.json"
    reports = {}
    installed = {}
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets), "MIZUME_RELEASE_POLICY": str(policy)}):
        dependency, split = program(binary, graph, archives["3.0.0"].stem)
        git(project, "init", "--quiet")
        for version, archive in archives.items():
            output = library_name(f"encoder-{version}")
            git(project, "add", "--", graph.name)
            git(project, "commit", "--quiet", "-m", f"Approve the encoder before evaluating {version}")
            baseline = git(project, "rev-parse", "HEAD").stdout.strip()
            policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=baseline, native_probe=dict(
                executable=str(probe), sha256=digest(probe), metrics=True))))
            before = graph.read_bytes()
            artifact = project / output
            revision = json.loads(before)["revision"]
            requests = {
                name: dict(revision=revision, output=output, edits=[
                    dict(op="replace", id=dependency, node=dict(kind="native_archive", name=ARCHIVE_NAME, sha256=archive.stem)),
                    dict(op="replace", id=split, node=dict(kind="i32", value=index)),
                ])
                for index, name in enumerate(POLICIES)
            }
            if one_request:
                trials, chosen, expected, published = select_release(binary, graph, revision, output, requests)
            else:
                trials = {}
                for name, request in requests.items():
                    trials[name] = preview(binary, graph, request)
                    if graph.read_bytes() != before or artifact.exists():
                        raise ValueError("a preview changed the published state")
                allowed = [name for name, report in trials.items() if "preflight_sha256" in report]
                chosen = min(allowed, key=lambda key: trials[key]["metrics"]["encoder_acquisitions"])
                expected = trials[chosen]
                alternative = next(policy for policy in allowed if policy != chosen)
                changed, refusal = call(binary, graph, "deliver",
                                        dict(requests[alternative], expected_preflight_sha256=expected["preflight_sha256"]))
                if not changed["isError"] or refusal["diagnostics"][0]["code"] != "release_preflight_changed":
                    raise ValueError("an alternative may not reuse the selected approval", refusal)
                if graph.read_bytes() != before or artifact.exists():
                    raise ValueError("a different approved candidate changed the published state")
                reply, published = call(binary, graph, "deliver",
                                        dict(requests[chosen], expected_preflight_sha256=expected["preflight_sha256"]))
                if (reply["isError"] or published["artifact"]["status"] != "published"
                        or published["artifact"]["sha256"] != expected["artifact_sha256"]
                        or published["native_probe"]["metrics"] != expected["metrics"]):
                    raise ValueError("the published program differs from the staged winner", published)
            observed = root / "observed.json"
            command([probe, artifact, observed], root)
            if digest(artifact) != expected["artifact_sha256"] or json.loads(observed.read_text()) != expected["metrics"]:
                raise ValueError("the published bytes do not match the measured candidate")
            if any(digest(path) != hash_value for path, hash_value in installed.items()):
                raise ValueError("publication changed an earlier artifact")
            installed[artifact] = expected["artifact_sha256"]
            wanted = "recreate_on_disable" if version == "3.0.0" else "reuse"
            prior_checked = published["preservation"]["checks"]["old_examples"]["passed"]
            checked_examples = len(published["verified_requirements"])
            if (prior_checked != int(version != "3.0.0") or checked_examples != 1
                    or chosen != wanted or expected["metrics"]["passed"] != 42
                    or expected["metrics"]["boundary_checks"] != 3):
                raise ValueError("unexpected outcome for the two actual dependency versions", version, chosen, published)
            reports[version] = dict(archive_sha256=archive.stem, revision=published["revision"], selected=chosen,
                                    previous_examples=prior_checked, verified_examples=checked_examples,
                                    trials=trials, native_probe=published["native_probe"],
                                    release_requests=1 if one_request else len(requests) + 1,
                                    **({} if one_request else {
                                        "different_candidate_refused": refusal["diagnostics"][0]["code"]}),
                                    source_controls=controls(root / f"controls-{version}", archive, probe, trials))
    return dict(processor_sha256=digest(binary), probe_sha256=digest(probe), releases=reports)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--one-request", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-turbojpeg-release-") as temporary:
        root = Path(temporary).resolve()
        builds = {version: build(args.repository.resolve(), version, RELEASES[version], root / version, static=True)
                  for version in VERSIONS}
        report = experiment(args.binary.resolve(), root, builds, one_request=args.one_request)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
