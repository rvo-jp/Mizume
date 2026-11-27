"""Select one native fmt adapter using two individually ambiguous saved cases."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.fmt_state_probe import CAPACITY, observe
from benchmarks.compatibility.fmt_state_revisions import ALTERNATE, DIGESTS, SIGNATURE, digest
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.literal_repair_replay import call


FORMATS = {"plain": "{}", "alternate": "{:#}", "padded": "{:08}", "both": "{:#08}"}
INPUTS = {"fraction": {"value": "1.125"}, "wide": {"value": "123456789"}}
EXPECTED = {
    "plain": {"fraction": "1.125", "wide": "123456789"},
    "alternate": {"fraction": "1.125", "wide": "123456789."},
    "padded": {"fraction": "0001.125", "wide": "123456789"},
    "both": {"fraction": "0001.125", "wide": "123456789."},
}
BRIDGE = r'''#define FMT_HEADER_ONLY
#include <fmt/format.h>
#include <cstdint>
#include <cstring>

template <typename Format>
int render(std::uint8_t* output, std::size_t capacity, const std::uint8_t* input,
           std::size_t length, Format format) {
    if (length != sizeof(double)) return -1;
    double value;
    std::memcpy(&value, input, length);
    auto text = format(value);
    if (text.size() > capacity) return -2;
    std::memcpy(output, text.data(), text.size());
    return static_cast<int>(text.size());
}
'''


def prepare(root, sources):
    source = sources / f"fmt-{ALTERNATE}.tar.gz"
    assert digest(source) == DIGESTS[ALTERNATE]
    release = root / "source"
    release.mkdir()
    command(["tar", "-xf", source, "--strip-components=1", "-C", release], root)
    bridge = root / "bridge.cpp"
    wrappers = [f'''extern "C" int native_{name}(std::uint8_t* out, std::size_t capacity,
                                       const std::uint8_t* in, std::size_t length) {{
    return render(out, capacity, in, length, [](double n) {{ return fmt::format("{pattern}", n); }});
}}
''' for name, pattern in FORMATS.items()]
    bridge.write_text(BRIDGE + "\n".join(wrappers))
    obj, archive, library = root / "bridge.o", root / "bridge.a", root / library_name("control")
    command(["clang++", "-std=c++17", "-O2", "-fPIC", "-Wno-deprecated-declarations",
             "-Wno-deprecated-literal-operator", "-I", release / "include", "-c", bridge, "-o", obj], root)
    command(["ar", "rcs", archive, obj], root)
    command(["clang++", *SHARED_COMPILER_OPTIONS, obj, "-o", library], root)
    actual = observe(library, [f"native_{name}" for name in FORMATS], INPUTS)
    observed = {name: {case: bytes(result["state"]).decode() for case, result in actual[f"native_{name}"].items()}
                for name in FORMATS}
    assert observed == EXPECTED, observed
    pinned = root / f"{digest(archive)}.a"
    archive.rename(pinned)
    return pinned, observed


def seed(binary, project, archive, missing):
    edit = GraphEdits()
    dependency = edit.node("native_archive", name="fmt", sha256=archive.stem)
    functions, exports, examples = [], {}, {}
    for name in FORMATS:
        native = edit.node("c_import", symbol=f"native_{name}", signature=SIGNATURE,
                           archive=dict(dependency=dependency))
        params = [edit.node("parameter", name="output", ty="byte_output"),
                  edit.node("parameter", name="input", ty="byte_view")]
        result = edit.node("unsafe_c_call", **{"import": native}, args=[edit.read(param) for param in params])
        function = edit.function(name, params, result)
        functions.append(function)
        exports[name] = edit.node("c_export", symbol=f"format_{name}", function=function, signature=SIGNATURE)
        for case, expected in EXPECTED[name].items():
            if (name, case) == missing:
                continue
            value = list(struct.pack("=d", float(INPUTS[case]["value"])))
            output = dict(initial=[0] * CAPACITY, expected=list(expected.encode().ljust(CAPACITY, b"\x00")))
            examples[name, case] = edit.node("requirement", targets=[exports[name]], retained=True,
                statement="Keep the formatting result for this input", expected_result=len(expected),
                inputs=[{"output":output}, value])
    edit.node("module", name="formatters", functions=functions, exports=functions)
    edit.commit(binary, project)
    return exports, examples


def run(root, binary, sources):
    archive, observed = prepare(root, sources)

    def request(project, name, arguments):
        reply, result = call(binary, project, name, arguments)
        assert not reply["isError"], result
        return result

    result = dict(fmt=ALTERNATE, input=INPUTS, observed=observed)
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(root)}):
        for missing in (None, ("both", "wide")):
            project = root / ("complete.spg.json" if missing is None else "partial.spg.json")
            exports, examples = seed(binary, project, archive, missing)
            before = project.read_bytes()
            cases = [dict(from_requirement=examples["padded", "fraction"]),
                     dict(from_requirement=examples["alternate", "wide"])]
            alias = dict(module="formatters", symbol="format_selected")
            arguments = dict(alias, case=dict(all_of=cases))
            if missing is not None:
                receipt = request(project, "alias_c_export", arguments)
                assert receipt == dict(status="unrecorded", revision=1, export=exports["both"], case_index=1)
                assert project.read_bytes() == before
                result["partial"] = receipt
                continue
            singles = [request(project, "alias_c_export", dict(alias, case=case)) for case in cases]
            assert [row["status"] for row in singles] == ["ambiguous", "ambiguous"]
            assert [row["exports"] for row in singles] == [
                [exports["padded"], exports["both"]], [exports["alternate"], exports["both"]]]
            assert project.read_bytes() == before
            receipt = request(project, "alias_c_export", arguments)
            assert receipt["status"] == "applied" and receipt["source"] == exports["both"]
            assert receipt["examples"] == [examples["both", case] for case in INPUTS]
            assert receipt["verified_requirements_count"] == len(examples)
            assert receipt["verified_alias_examples_count"] == len(cases)
            prior, current = (json.loads(raw)["nodes"] for raw in (before, project.read_bytes()))
            inserted = current.pop(str(receipt["export"]))
            original = current[str(exports["both"])]
            assert current == prior and inserted == dict(original, symbol="format_selected")
            assert receipt["verified_change"]["preserved_nodes"] == len(prior)
            image = root / library_name("selected")
            request(project, "build", dict(artifact="dylib", output=image.name))
            executed = observe(image, ["format_selected"], INPUTS)["format_selected"]
            assert {case: bytes(outcome["state"]).decode() for case, outcome in executed.items()} == observed["both"]
            result.update(singles=singles, request=arguments, receipt=receipt)
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-fmt-selection-") as temporary:
        result = run(Path(temporary).resolve(), args.binary.resolve(), args.archives.resolve())
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
