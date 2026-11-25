"""Build a scalar UTF-16LE converter through Coctra and compare released simdutf behavior."""

import argparse
from collections import Counter
import ctypes
import json
from pathlib import Path
import tempfile

from api_migration import GraphEdits, ROOT, submit
from literal_repair_replay import call
from provenance.simdutf_observations import VERSIONS, build_probe, read_observations, run, utf16_inputs


DETAILS_VERSION = "v9.2.0"
LEGACY_VERSION = "v9.1.0"
STATUS = {"complete": 0, "capacity": 1, "surrogate": 2}
SENTINEL = 0xA5
FAULT = "--utf16-consumption-fault"
RUST_CONTROL = Path(__file__).with_name("provenance") / "simdutf_std.rs"


class Converter(GraphEdits):
    def size(self, value):
        return self.node("size", value=value)

    def block(self, statements):
        return self.node("block", statements=statements)

    def parameter(self, name, ty):
        return self.node("parameter", name=name, ty=ty)

    def bind(self, name, ty, value):
        return self.node("let", name=name, ty=ty, value=value)

    def assign(self, binding, value):
        return self.node("set", binding=binding, value=value)

    def branch(self, condition, yes, no=()):
        return self.node("if", condition=condition, then_block=self.block(yes), else_block=self.block(list(no)))

    def invoke(self, function, *args):
        return self.node("call", function=function, args=list(args))

    def routine(self, name, params, returns, result, body=()):
        return self.node("function", name=name, params=params, body=self.block(list(body)),
                         returns=returns, result=result)

    def offset(self, binding, distance):
        return self.binary("size_add", self.read(binding), self.size(distance))

    def unit_reader(self):
        source = self.parameter("source", "byte_view")
        index = self.parameter("index", "size")
        low = self.node("view_byte", view=self.read(source), index=self.read(index))
        high = self.node("view_byte", view=self.read(source), index=self.offset(index, 1))
        unit = self.binary("add", low, self.binary("multiply", high, self.integer(256)))
        return self.routine("read_unit_le", [source, index], "i32", unit)

    def convert(self, read_unit, record, fields):
        e = self
        i32, size = e.integer, e.size
        read, binary = e.read, e.binary
        source = e.parameter("source", "byte_view")
        output = e.parameter("output", "byte_output")
        length = e.bind("length_bytes", "size", e.node("view_len", view=read(source)))
        capacity = e.bind("capacity", "size", e.node("view_len", view=read(output)))
        cursor = e.bind("cursor_bytes", "size", size(0))
        consumed = e.bind("consumed_units", "size", size(0))
        written = e.bind("written_bytes", "size", size(0))
        status = e.bind("status", "i32", i32(STATUS["complete"]))

        def is_status(name):
            return binary("equal", read(status), i32(STATUS[name]))

        def report(name):
            return e.assign(status, i32(STATUS[name]))

        def shift(binding, bits):
            return binary("logical_shift_right", read(binding), i32(bits))

        def has_remaining(binding, at, n):
            return binary("size_less_than", size(n - 1), binary("size_subtract", read(binding), read(at)))

        def emit(point, width, units):
            if width == 1:
                encoded = [read(point)]
            else:
                prefix = {2: 0xC0, 3: 0xE0, 4: 0xF0}[width]
                encoded = [binary("add", i32(prefix), shift(point, 6 * (width - 1)))]
                for bits in range(6 * (width - 2), -1, -6):
                    high = binary("multiply", shift(point, bits + 6), i32(64))
                    payload = binary("subtract", shift(point, bits), high)
                    encoded.append(binary("add", i32(0x80), payload))
            writes = [e.bind(f"stored_{index}", "bool", e.node("view_write_byte", view=read(output),
                             index=e.offset(written, index), value=byte)) for index, byte in enumerate(encoded)]
            return [*writes, e.assign(written, e.offset(written, width)),
                    e.assign(cursor, e.offset(cursor, 2 * units)), e.assign(consumed, e.offset(consumed, units))]

        def with_room(width, statements):
            return e.branch(has_remaining(capacity, written, width), statements, [report("capacity")])

        def below(binding, limit):
            return binary("less_than", read(binding), i32(limit))

        first = e.bind("first_unit", "i32", e.invoke(read_unit, read(source), read(cursor)))
        second = e.bind("second_unit", "i32", e.invoke(read_unit, read(source), e.offset(cursor, 2)))
        low_pair = binary("and", binary("less_than", i32(0xDBFF), read(second)), below(second, 0xE000))
        leading = binary("subtract", read(first), i32(0xD800))
        trailing = binary("subtract", read(second), i32(0xDC00))
        pair_bits = binary("add", binary("multiply", leading, i32(1024)), trailing)
        point = e.bind("code_point", "i32", binary("add", i32(0x10000), pair_bits))
        pair = e.branch(low_pair, [point, *emit(point, 4, 2)], [report("surrogate")])
        high_and_second = binary("and", below(first, 0xDC00), has_remaining(length, cursor, 4))
        surrogate = with_room(4, [e.branch(high_and_second, [second, pair], [report("surrogate")])])
        single = binary("or", below(first, 0xD800), binary("less_than", i32(0xDFFF), read(first)))
        three_or_pair = e.branch(single, [with_room(3, emit(first, 3, 1))], [surrogate])
        two_or_more = e.branch(below(first, 0x800), [with_room(2, emit(first, 2, 1))], [three_or_pair])
        convert_unit = e.branch(below(first, 0x80), [with_room(1, emit(first, 1, 1))], [two_or_more])
        loop = e.node("while", condition=binary("and", is_status("complete"), has_remaining(length, cursor, 2)),
                      body=e.block([first, convert_unit]))

        # The study's byte-oriented boundary also rejects odd lengths, which cannot be passed
        # to simdutf's code-unit interface. Reduce to the low bit without narrowing the cursor.
        low_bits = e.bind("length_low_bits", "i32", e.node("size_low_i32", value=read(length)))
        even = binary("equal", read(low_bits), binary("multiply", shift(low_bits, 1), i32(2)))
        decode = e.branch(even, [loop], [e.assign(status, i32(3))])

        # This no-op marks the reporting point for the probe's single controlled mutation.
        # The mutation leaves the conversion and the legacy facade's observations unchanged.
        adjustment = size(0)
        report_consumed = e.branch(is_status("surrogate"),
                                  [e.assign(consumed, binary("size_add", read(consumed), adjustment))])
        result = e.node("record_value", record=record, fields=[{"field": field, "value": read(binding)}
                        for field, binding in zip(fields, (status, consumed, written), strict=True)])
        detail = e.routine("convert_details", [source, output], {"record": record}, result,
                           [length, capacity, cursor, consumed, written, status, low_bits, decode, report_consumed])
        return detail, adjustment

    def projection(self, record, fields):
        status, _, written = fields
        detail = self.parameter("detail", {"record": record})
        code = self.node("record_get", value=self.read(detail), field=status)
        count = self.bind("count", "size", self.size(0))
        copy = self.assign(count, self.node("record_get", value=self.read(detail), field=written))
        checked = self.branch(self.binary("less_than", code, self.integer(STATUS["surrogate"])), [copy])
        return self.routine("project_legacy_count", [detail], "size", self.read(count), [count, checked])


def build_converter(binary, source):
    graph = Converter()
    fields = [graph.node("record_field", name=name, ty=ty)
              for name, ty in (("status", "i32"), ("consumed", "size"), ("written", "size"))]
    record = graph.node("record_type", name="Conversion", fields=fields)
    read_unit = graph.unit_reader()
    detailed, adjustment = graph.convert(read_unit, record, fields)
    projector = graph.projection(record, fields)
    params = [graph.parameter("source", "byte_view"), graph.parameter("output", "byte_output")]
    facade = graph.routine("convert_prefix", params, "size", graph.node("hole", ty="size"))
    graph.node("module", name="utf16", functions=[read_unit, detailed, projector, facade], exports=[detailed, facade])
    graph.node("c_export", function=facade, symbol="convert_prefix",
               signature={"params": ["const_bytes", "mutable_bytes"], "returns": "size"})
    delegation = graph.node("requirement", statement="Call the detailed conversion once and project its legacy count",
                            targets=[facade], retained=True, delegation={"function":detailed,"project":projector})
    graph.commit(binary, source)
    applied = request(binary, source, "apply", revision=1, edits=[{"op":"implement_delegation","requirement":delegation}])
    if applied["refactorings"] != [{"edit":0,"requirement":delegation,"implemented_wrappers":1}]:
        raise ValueError("legacy facade was not generated")
    return facade, detailed, record, fields, adjustment


def request(binary, source, tool, **arguments):
    reply, result = call(binary, source, tool, arguments)
    if reply["isError"]:
        raise ValueError(f"{tool} failed: {result}")
    return result


def writable(payload, capacity):
    initial = [SENTINEL] * capacity
    expected = list(payload) + initial[len(payload):]
    if len(expected) != len(initial):
        raise ValueError("published output exceeded its capacity")
    return {"output": {"initial": initial, "expected": expected}}


def native_c_facade(binary, source, fixtures, legacy, details, name):
    path = source.with_name(f"{name}.dylib")
    submit(binary, source, [{"op":"compile","artifact":"dylib","output":str(path)}])
    lib = ctypes.CDLL(str(path))
    native = lib.convert_prefix
    native.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
    native.restype = ctypes.c_size_t
    cases = Counter()
    for (label, limit), (count, packed) in legacy.items():
        capacity = int(limit)
        payload = fixtures[label]
        target = ctypes.create_string_buffer(bytes([SENTINEL]) * (capacity + 4), capacity + 4)
        if native(payload, len(payload), ctypes.byref(target, 2), capacity) != int(count):
            raise ValueError(f"C ABI legacy return changed at {label} capacity {capacity}")
        if target.raw[:2] != bytes([SENTINEL]) * 2 or target.raw[-2:] != bytes([SENTINEL]) * 2:
            raise ValueError(f"C ABI touched out-of-capacity bytes at {label} capacity {capacity}")
        cases["legacy_counts_and_bounds"] += 1
        if details[label, limit][2] != "surrogate":
            expected = writable(bytes.fromhex(packed), capacity)["output"]["expected"]
            if target.raw[2:-2] != bytes(expected):
                raise ValueError(f"C ABI legacy output changed at {label} capacity {capacity}")
            cases["published_legacy_writes"] += 1
    return dict(cases)


def install_examples(binary, source, fixtures, legacy, details, converter):
    public, detailed, record, fields, _ = converter
    phases = {}
    for phase, rows in (("legacy", legacy), ("detailed", details)):
        revision = json.loads(source.read_bytes())["revision"]
        function = public if phase == "legacy" else detailed
        edits = []
        for (label, limit), row in rows.items():
            capacity = int(limit)
            if phase == "detailed":
                _, _, reason, count, written, _, payload = row
                values = [STATUS[reason], {"size":int(count)}, {"size":int(written)}]
                expected = {"record":record,"fields":dict(zip(map(str, fields), values, strict=True))}
                output = writable(bytes.fromhex(payload), capacity)
            else:
                count, payload = row
                expected = {"size":int(count)}
                # The legacy API does not report any prefix already written on invalid input.
                if details[label, limit][2] == "surrogate":
                    output = {"output": {"initial": [SENTINEL] * capacity}}
                else:
                    output = writable(bytes.fromhex(payload), capacity)
            edits.append({"op":"insert","node":{"kind":"requirement","targets":[function],"retained":True,
                          "statement":f"{phase} {label} output capacity {limit}",
                          "inputs":[list(fixtures[label]), output],"expected_result":expected}})
        accepted = request(binary, source, "apply", revision=revision, verify=True, edits=edits)
        checked = len(accepted["verified_requirements"])
        if checked != len(rows) + (len(legacy) if phase == "detailed" else 0):
            raise ValueError(f"expected all {phase} requirements to be verified: {accepted}")
        phases[phase] = {"new_cases":len(edits),"verified_requirements":checked}
    return phases


def replay_fault(binary, source, adjustment, cases, failures):
    base = source.with_name("base.spg.json")
    known_good = source.read_bytes()
    base.write_bytes(known_good)
    fault = {"op":"replace","id":adjustment,"node":{"kind":"size","value":1}}
    revision = json.loads(known_good)["revision"]
    response, refused = call(binary, source, "apply", {"revision":revision,"verify":True,"edits":[fault]})
    if not response["isError"] or source.read_bytes() != known_good:
        raise ValueError(f"verified change did not roll back: {refused}")
    request(binary, source, "apply", revision=revision, edits=[fault])
    reports = request(binary, source, "review", base=base.name, section="prior_summary",
                      example_scope="affected", compare_baseline=True)
    comparison = reports["baseline_comparison"]
    if comparison["regression"] != failures or comparison["passes_in_both"] != cases - failures:
        raise ValueError(f"unexpected differences in replay: {comparison}")
    return {"verified_apply_rolled_back":True,"review":comparison}


def source_controls(probe, root, fixtures, details, rustc):
    expected = {key: row[2:] for key, row in details.items()}
    altered = {key: (reason, str(int(used) + (reason == "surrogate")), written, legacy, payload)
               for key, (reason, used, written, legacy, payload) in expected.items()}
    faulty, _ = read_observations(probe, FAULT)
    if any(row[:2] != details[key][:2] for key, row in faulty["utf16"].items()):
        raise ValueError("C++ fault changed the old public observation")
    if {key: row[2:] for key, row in faulty["utf16"].items()} != altered:
        raise ValueError("C++ fault changed something other than the planned field")

    native = root / "rust-std-control"
    run(rustc, "--edition=2024", "-D", "warnings", "-O", RUST_CONTROL, "-o", native)
    inputs = "".join(f"{label}\t{limit}\t{fixtures[label].hex()}\n" for label, limit in expected).encode()
    for flags, want in (((), expected), ((FAULT,), altered)):
        rows = [line.split("\t") for line in run(native, *flags, input=inputs).decode().splitlines()]
        observations = {(label, limit): tuple(fields) for label, limit, *fields in rows}
        if len(rows) != len(want) or observations != want:
            raise ValueError(f"Rust {flags or 'control'} diverges from the published reference")
    failures = sum(expected[key] != altered[key] for key in expected)
    return {"cases":len(expected),"changed_legacy":0,"changed_details":failures}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="local simdutf repository with the required release commits")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    parser.add_argument("--cxx", default="clang++")
    parser.add_argument("--rustc", default="rustc")
    args = parser.parse_args()
    binary = args.binary.resolve()
    repository = args.repository.resolve()
    with tempfile.TemporaryDirectory(prefix="coctra-simdutf-compatibility-") as directory:
        root = Path(directory).resolve()
        old_probe = build_probe(repository, root / LEGACY_VERSION, args.cxx, LEGACY_VERSION)
        probe = build_probe(repository, root / DETAILS_VERSION, args.cxx, DETAILS_VERSION)
        fixtures = utf16_inputs(probe)
        older, older_sha = read_observations(old_probe)
        newer, newer_sha = read_observations(probe)
        legacy, details = older["utf16"], newer["utf16"]
        if legacy.keys() != details.keys() or {key[0] for key in details} != fixtures.keys():
            raise ValueError("published fixture keys differ")
        for key, row in legacy.items():
            if row != details[key][:2] or row[0] != details[key][5]:
                raise ValueError(f"upstream legacy expectation changed at {key}")

        source = root / "conversion.spg.json"
        converter = build_converter(binary, source)
        phases = install_examples(binary, source, fixtures, legacy, details, converter)
        graph_nodes = len(json.loads(source.read_bytes())["nodes"])
        native = native_c_facade(binary, source, fixtures, legacy, details, "good")
        controls = source_controls(probe, root, fixtures, details, args.rustc)
        comparison = replay_fault(binary, source, converter[-1], len(legacy) + len(details), controls["changed_details"])
        after_mutation = native_c_facade(binary, source, fixtures, legacy, details, "mutated")
        if native != after_mutation:
            raise ValueError("legacy view detected the controlled mutation")

    print(json.dumps({"versions": {version:{"commit":VERSIONS[version][0],"probe_stdout_sha256":checksum}
                     for version, checksum in ((LEGACY_VERSION, older_sha), (DETAILS_VERSION, newer_sha))},
                     "coctra_graph_nodes":graph_nodes,"phases":phases,
                     "external_legacy_c_abi_before_and_after_mutation":native,
                     "reported_consumed_units_incremented_on_surrogate_error":comparison,
                     "source_controls_same_observations":{"rust":controls,"cpp":controls},
                     "compilers":{"rustc":run(args.rustc, "--version").decode().strip(),
                                  "cxx":run(args.cxx, "--version").decode().splitlines()[0]}},
                     indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
