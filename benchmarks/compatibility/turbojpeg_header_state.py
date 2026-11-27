"""Calibrate image-metadata freshness across the TurboJPEG 2 → 3 boundary."""

from argparse import ArgumentParser
from contextlib import contextmanager
import ctypes as c
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.turbojpeg_mode_state import BYTE_POINTER, RELEASES, build, c_constants
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.literal_repair_replay import call


HEADER_IDS = ("TJINIT_DECOMPRESS", "TJPARAM_JPEGWIDTH", "TJPARAM_JPEGHEIGHT", "TJPF_RGB")
DIMENSIONS = {"image_a": [13, 7], "image_b": [19, 11], "abbreviated_b": [19, 11], "tables": [-1, -1]}
SEQUENCE = ("image_a", "tables", "image_b", "tables", "tables", "image_a")
BOUNDARY = "image_dimension"
MISSING = -777


def header_examples(fixtures):
    for name, values in DIMENSIONS.items():
        for axis, expected in enumerate(values):
            yield f"Read axis {axis} of {name} without prior decoder state", fixtures[name], axis, expected


def input_bytes(data):
    return (c.c_ubyte * len(data)).from_buffer_copy(data)


def bind(library, name, returns, *arguments):
    function = getattr(library, name)
    function.restype = returns
    function.argtypes = arguments
    return function


class HeaderApi:
    def __init__(self, library, parameters):
        self.parameters = parameters
        if parameters:
            self.init = bind(library, "tj3Init", c.c_void_p, c.c_int)
            self.close = bind(library, "tj3Destroy", None, c.c_void_p)
            self.read = bind(library, "tj3DecompressHeader", c.c_int, c.c_void_p, BYTE_POINTER, c.c_size_t)
            self.get = bind(library, "tj3Get", c.c_int, c.c_void_p, c.c_int)
            self.decode_pixels = bind(library, "tj3Decompress8", c.c_int, c.c_void_p, BYTE_POINTER, c.c_size_t,
                                      BYTE_POINTER, c.c_int, c.c_int)
        else:
            self.init = bind(library, "tjInitDecompress", c.c_void_p)
            self.close = bind(library, "tjDestroy", c.c_int, c.c_void_p)
            self.read = bind(library, "tjDecompressHeader3", c.c_int, c.c_void_p, BYTE_POINTER, c.c_ulong,
                             *([c.POINTER(c.c_int)] * 4))

    @contextmanager
    def handle(self):
        args = (self.parameters["TJINIT_DECOMPRESS"],) if self.parameters else ()
        handle = self.init(*args)
        if not handle:
            raise ValueError("the decoder did not allocate a handle")
        try:
            yield handle
        finally:
            if self.close(handle) not in (0, None):
                raise ValueError("the decoder did not release its handle")

    def observe(self, handle, data):
        incoming = input_bytes(data)
        args = (handle, incoming, len(data))
        if self.parameters:
            status = self.read(*args)
            dimensions = [self.get(handle, self.parameters[field]) for field in HEADER_IDS[1:3]]
        else:
            fields = [c.c_int(MISSING) for _ in range(4)]
            status = self.read(*args, *(c.byref(value) for value in fields))
            dimensions = [value.value for value in fields[:2]]
        return dict(status=status, dimensions=dimensions)

    def decode(self, handle, data):
        width, height = DIMENSIONS["image_b"]
        output = (c.c_ubyte * (width * height * 3))()
        status = self.decode_pixels(handle, input_bytes(data), len(data), output, 0, self.parameters["TJPF_RGB"])
        return status, bytes(output)


def observe_order(api, fixtures):
    with api.handle() as handle:
        history = [api.observe(handle, fixtures[name]) for name in SEQUENCE]
    standalone = {}
    for name in ("image_a", "image_b", "tables"):
        with api.handle() as handle:
            standalone[name] = api.observe(handle, fixtures[name])
    assert all(history[index] == dict(status=0, dimensions=DIMENSIONS[name])
               for index, name in enumerate(SEQUENCE) if name != "tables")
    report = dict(sequence=history, standalone=standalone)
    if api.parameters:
        with api.handle() as handle:
            full_status, full_pixels = api.decode(handle, fixtures["image_b"])
        with api.handle() as handle:
            unprimed_status, _ = api.decode(handle, fixtures["abbreviated_b"])
        with api.handle() as handle:
            table_status = api.observe(handle, fixtures["tables"])
            primed_status, primed_pixels = api.decode(handle, fixtures["abbreviated_b"])
        assert full_status == primed_status == 0 and unprimed_status != 0 and full_pixels == primed_pixels
        assert table_status == dict(status=0, dimensions=[-1, -1])
        report["abbreviated_b"] = dict(unprimed_status=unprimed_status, primed_status=primed_status,
                                      same_pixels_as_full=full_pixels == primed_pixels)
    return report


def setup_graph(binary, graph, header, digest, fixtures, parameters, *, acquire="tj3Init", release="tj3Destroy"):
    e = GraphEdits()
    archive = e.node("native_archive", name="TurboJPEG", sha256=digest)
    decoder = e.node("c_resource", c_tag="void", acquire=acquire, acquire_params=["i32"],
                     release=release, archive={"dependency": archive})
    parse, get = e.next_id, e.next_id + 1
    e.next_id += 2
    handle = dict(kind="resource", parameter=0, resource=decoder)
    e.requests.append(dict(op="import_c_header", header=header, imports=[
        dict(symbol="tj3DecompressHeader", arguments=[handle, dict(kind="bytes", address=1, length=2)]),
        dict(symbol="tj3Get", arguments=[handle, dict(kind="value", parameter=1)]),
    ]))
    data = e.node("parameter", name="data", ty="byte_view")
    axis = e.node("parameter", name="axis", ty="i32")
    result = e.node("let", name="extent", ty="i32", value=e.integer(-1))
    mode = e.integer(parameters["TJINIT_DECOMPRESS"])
    scope = e.node("with_c_resource", resource=decoder, args=[mode], body=0, on_unavailable=0)
    parsed = e.node("unsafe_c_call", **{"import": parse, "args": [e.read(data)], "scope": scope})
    statements = []
    for index, field in enumerate(HEADER_IDS[1:3]):
        condition = e.binary("equal", e.read(axis), e.integer(index))
        queried = e.node("unsafe_c_call", **{"import": get, "args": [e.integer(parameters[field])], "scope": scope})
        assign = e.node("set", binding=result, value=queried)
        statements.append(e.node("if", condition=condition, then_block=e.node("block", statements=[assign]),
                                 else_block=e.node("block", statements=[])))
    success = e.node("if", condition=e.binary("equal", parsed, e.integer(0)),
                     then_block=e.node("block", statements=statements), else_block=e.node("block", statements=[]))
    body = e.node("block", statements=[success])
    unavailable = e.node("block", statements=[])
    e.requests.append(dict(op="replace", id=scope, node=dict(kind="with_c_resource", resource=decoder, args=[mode],
                                                             body=body, on_unavailable=unavailable)))
    entry = e.node("function", name=BOUNDARY, params=[data, axis], returns="i32", result=e.read(result),
                   body=e.node("block", statements=[result, scope]))
    output = e.node("c_export", symbol=BOUNDARY, function=entry,
                    signature=dict(params=["const_u8_bytes", "i32"], returns="i32"))
    e.node("module", name="images", functions=[entry], exports=[entry])
    for description, data, axis, expected in header_examples(fixtures):
        e.node("requirement", statement=description, targets=[output], retained=True,
               inputs=[list(data), axis], expected_result=expected)
    e.commit(binary, graph)
    return archive, output


def verify_publication(binary, root, assets, builds, fixtures, parameters):
    graph = root / "decoder.spg.json"
    policy = root / "release.json"
    git(root, "init", "--quiet")
    prior = None
    revision = 1
    releases = {}
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
        for version, target in parameters.items():
            library, include = builds[version]
            digest = sha256(library.read_bytes()).hexdigest()
            copyfile(library, assets / f"{digest}.a")
            header = f"turbojpeg-{version}.h"
            copyfile(include / "turbojpeg.h", root / header)
            git(root, "add", "--", header)
            git(root, "commit", "--quiet", "-m", f"Approve the TurboJPEG {version} header")
            approval = git(root, "rev-parse", "HEAD").stdout.strip()
            if prior is None:
                dependency, _ = setup_graph(binary, graph, header, digest, fixtures, target)
                edits = []
            else:
                edits = [dict(op="update_native_archive", id=dependency, header=header, sha256=digest)]
            approved = dict(format=1, artifact="dylib", preserve_from=prior, native_headers=[
                dict(archive=dependency, sha256=digest, commit=approval, header=header, files=[header]),
            ])
            policy.write_text(json.dumps(approved))
            output = library_name(f"header-{version}")
            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                response, receipt = call(binary, graph, "deliver", dict(revision=revision, output=output, edits=edits))
            if response["isError"] or receipt["artifact"]["status"] != "published":
                raise ValueError("header probe was not published", receipt)
            assert receipt["native_headers"] == [dict(archive=dependency, checked_import_symbols=4)]
            assert len(receipt["verified_requirements"]) == 2 * len(DIMENSIONS)
            if prior:
                assert receipt["refactorings"] == [dict(edit=0, native_archive=dependency, checked_import_symbols=4)]
                assert receipt["preservation"]["checks"]["old_examples"]["passed"] == 2 * len(DIMENSIONS)
            image = c.CDLL(str(root / output))
            extent = bind(image, BOUNDARY, c.c_int32, BYTE_POINTER, c.c_size_t, c.c_int32)
            order = (*SEQUENCE, "abbreviated_b", "tables", "image_b")
            observed = [[extent(input_bytes(fixtures[name]), len(fixtures[name]), axis) for axis in range(2)]
                        for name in order]
            assert observed == [DIMENSIONS[name] for name in order], observed
            releases[version] = dict(verified_requirements=len(receipt["verified_requirements"]),
                                     history_checks=2 * len(order), checked_import_symbols=4, binding_update_edits=len(edits))
            revision = receipt["revision"]
            prior = checkpoint(graph, f"Approve the probe using TurboJPEG {version}")
    return releases


def generate_fixtures(root, archive, include):
    generator = root / "make-fixtures"
    command(["clang", "-std=c17", "-Wall", "-Wextra", "-Werror", "-I", include, "-I", archive.parent,
             Path(__file__).with_name("turbojpeg_header_fixtures.c"), archive, "-o", generator], root)
    command([generator], root)
    return {name: (root / f"{name}.jpg").read_bytes() for name in DIMENSIONS}


def run(binary, repository, root):
    builds = {version: build(repository, version, revision, root / version, static=True)
              for version, revision in RELEASES.items()}
    fixtures = generate_fixtures(root, *builds["3.1.0"])
    parameters = {}
    observations = {}
    for version, (archive, include) in builds.items():
        hosted = archive.parent / library_name("reference")
        force = ["-Wl,--whole-archive", archive, "-Wl,--no-whole-archive"] if LINUX else ["-Xlinker", "-force_load", "-Xlinker", archive]
        command(["clang", *SHARED_COMPILER_OPTIONS, *force, "-o", hosted], archive.parent)
        reference = c.CDLL(str(hosted))
        observations[version] = {"legacy_api": observe_order(HeaderApi(reference, None), fixtures)}
        if version != "2.1.5.1":
            parameters[version] = c_constants(include, archive.parent, HEADER_IDS)
            observations[version]["modern_api"] = observe_order(HeaderApi(reference, parameters[version]), fixtures)
    assert parameters["3.0.0"] == parameters["3.1.0"]
    old = observations["2.1.5.1"]["legacy_api"]
    assert old["standalone"]["tables"] == dict(status=0, dimensions=[MISSING, MISSING])
    for index, preceding in ((1, "image_a"), (3, "image_b"), (4, "image_b")):
        assert old["sequence"][index] == old["standalone"]["tables"]
        for version in parameters:
            for api in observations[version].values():
                assert api["sequence"][index] == dict(status=0, dimensions=DIMENSIONS[preceding])
    project = root / "project"
    project.mkdir()
    assets = root / "archives"
    assets.mkdir()
    return dict(releases=RELEASES, mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                corpus={name: sha256(data).hexdigest() for name, data in fixtures.items()},
                order=SEQUENCE, observations=observations,
                publication=verify_publication(binary, project, assets, builds, fixtures, parameters))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-turbojpeg-header-") as temporary:
        report = run(args.binary.resolve(), args.repository.resolve(), Path(temporary).resolve())
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
