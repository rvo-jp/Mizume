"""Construct the paired-file line-ending subset as structural edits."""

import json

from benchmarks.file_folds.derive_coupled_join import function, get, record_value
from benchmarks.support import GraphEdits

CAP = 16384
LAST = {"noeol": 0, "dos": 1, "unix": 2, "mac": 3}
COUNTS = ("dos", "unix", "mac")


class Construction:
    def __init__(self, revision=0, next_id=1):
        self.e = GraphEdits(revision, next_id)
        self.node = self.e.node
        self.integer = self.e.integer
        self.read = self.e.read
        self.op = self.e.binary

    def flag(self, value):
        return self.node("bool", value=value)

    def param(self, name, ty):
        return self.node("parameter", name=name, ty=ty)

    def bind(self, name, ty, value):
        return self.node("let", name=name, ty=ty, value=value)

    def set(self, binding, value):
        return self.node("set", binding=binding, value=value)

    def branch(self, condition, yes, no=()):
        return self.node("if", condition=condition, then_block=self.block(yes), else_block=self.block(no))

    def block(self, statements):
        return self.node("block", statements=list(statements))

    def invoke(self, target, *arguments):
        return self.node("call", function=target, args=list(arguments))

    def function(self, name, arguments, result, kind, statements=()):
        return function(self.e, name, arguments, result, kind, statements=statements)

    def field(self, bound, field):
        return get(self.e, bound, field)

    def record(self, name, items):
        fields = {name: self.node("record_field", name=name, ty=ty) for name, ty in items}
        return self.node("record_type", name=name, fields=list(fields.values())), fields

    def value(self, record, fields, values):
        return record_value(self.e, record, fields.values(), values)

    def replace(self, id, **node):
        self.e.requests.append(dict(op="replace", id=id, node=node))

    def base(self, *, ascii_controls=False):
        # The byte classification is shared by both the report and the writer.
        incoming = self.param("incoming", "i32")
        kind = self.bind("kind", "i32", self.integer(0))
        classes = [
            self.branch(self.op("equal", self.read(incoming), self.integer(byte)),
                        [self.set(kind, self.integer(tag))])
            for byte, tag in ((13, 1), (10, 2))
        ]
        if ascii_controls:
            at_least_14 = self.op("less_than", self.integer(13), self.read(incoming))
            binary = self.op("or",
                self.op("or", self.op("less_than", self.read(incoming), self.integer(9)),
                    self.op("equal", self.read(incoming), self.integer(11))),
                self.op("and", at_least_14,
                    self.op("less_than", self.read(incoming), self.integer(32))))
        else:
            binary = self.op("equal", self.read(incoming), self.integer(0))
        classes.append(self.branch(binary, [self.set(kind, self.integer(3))]))
        category = self.function("octet_category", [incoming], self.read(kind), "i32", [kind, *classes])

        state, fields = self.record("LineScan", [
            ("pending", "bool"), *((name, "i32") for name in COUNTS)
        ])
        result, report_fields = self.record("LineInfo", [
            ("accepted", "bool"), *((name, "i32") for name in COUNTS)
        ])
        ty, report_ty = dict(record=state), dict(record=result)
        initial = self.function("initial_scan", [], self.value(state, fields, [
            self.flag(False), *(self.integer(0) for _ in COUNTS)
        ]), ty)

        previous = self.param("previous", ty)
        incoming = self.param("incoming", "i32")
        octet = self.bind("octet", "i32", self.invoke(category, self.read(incoming)))
        counts = {name: self.bind(name, "i32", self.field(previous, fields[name])) for name in COUNTS}
        def is_octet(classification):
            return self.op("equal", self.read(octet), self.integer(classification))
        def bump(name):
            binding = counts[name]
            return self.set(binding, self.op("add", self.read(binding), self.integer(1)))
        pending = self.field(previous, fields["pending"])
        line = self.branch(is_octet(2), [
            self.branch(pending, [bump("dos")], [bump("unix")]),
        ], [self.branch(self.field(previous, fields["pending"]), [bump("mac")])])
        step = self.function("count_line", [previous, incoming],
             self.value(state, fields, [
                 is_octet(1), *(self.read(counts[name]) for name in COUNTS)
             ]), ty, [octet, *counts.values(), line])

        state_value = self.param("state", ty)
        final_mac = self.bind("mac", "i32", self.field(state_value, fields["mac"]))
        finish = self.function("end_of_file", [state_value], self.value(result, report_fields, [
            self.flag(True), self.field(state_value, fields["dos"]), self.field(state_value, fields["unix"]),
            self.read(final_mac)
        ]), report_ty, [
            final_mac, self.branch(self.field(state_value, fields["pending"]), [
                self.set(final_mac, self.op("add", self.read(final_mac), self.integer(1))),
            ])
        ])
        walk, _, _, _ = self.e.byte_fold("walk_lines", step, ty)
        bytes_in = self.param("bytes", "byte_view")
        report = self.function("inspect_bytes", [bytes_in],
            self.invoke(finish, self.invoke(walk, self.invoke(initial), self.read(bytes_in))), report_ty)
        rewrite = self.rewrite(category)
        return dict(category=category, report=report, report_fields=report_fields, rewrite=rewrite,
                    state=state, result=result, pending_field=fields["pending"], initial=initial,
                    step=step, finish=finish, octet=octet,
                    members=[category, initial, step, finish, walk, report, rewrite])

    def add_terminal_observation(self, graph, base):
        nodes = graph["nodes"]

        def add_field(record):
            field = self.node("record_field", name="last", ty="i32")
            shape = nodes[str(record)]
            self.replace(record, **dict(shape, fields=[*shape["fields"], field]))
            return field

        def append_result(function, field, value):
            function = nodes[str(function)]
            result = function["result"]
            node = nodes[str(result)]
            self.replace(result, **dict(node, fields=[*node["fields"], dict(field=field, value=value)]))

        def append_statements(function, *statements):
            body = nodes[str(function)]["body"]
            node = nodes[str(body)]
            self.replace(body, **dict(node, statements=[*node["statements"], *statements]))

        state_field = add_field(base["state"])
        result_field = add_field(base["result"])
        append_result(base["initial"], state_field, self.integer(LAST["noeol"]))
        previous, _ = nodes[str(base["step"])]["params"]
        last = self.bind("last", "i32", self.integer(LAST["noeol"]))
        ended_with_lf = self.op("equal", self.read(base["octet"]), self.integer(2))
        append_statements(base["step"], last, self.branch(ended_with_lf, [
            self.branch(self.field(previous, base["pending_field"]),
                        [self.set(last, self.integer(LAST["dos"]))],
                        [self.set(last, self.integer(LAST["unix"]))]),
        ]))
        append_result(base["step"], state_field, self.read(last))
        final_state, = nodes[str(base["finish"])]["params"]
        final = self.bind("last", "i32", self.field(final_state, state_field))
        append_statements(base["finish"], final, self.branch(self.field(final_state, base["pending_field"]), [
            self.set(final, self.integer(LAST["mac"]))
        ]))
        append_result(base["finish"], result_field, self.read(final))
        return dict(base, report_fields=dict(base["report_fields"], last=result_field))

    def rewrite(self, category):
        source, target = self.param("source", "path"), self.param("target", "path")
        strict, emit_empty = self.param("strict", "bool"), self.param("emit_empty", "bool")
        incoming = self.node("byte_buffer", name="incoming", source=self.read(source))
        converted = self.node("byte_buffer", name="converted")
        offset = self.bind("offset", "i32", self.integer(0))
        pending = self.bind("pending", "bool", self.flag(False))
        binary = self.bind("binary", "bool", self.flag(False))
        status = self.bind("status", "i32", self.integer(0))
        byte = self.bind("byte", "i32", self.node("byte_at", buffer=incoming, index=self.read(offset)))
        octet = self.bind("octet", "i32", self.invoke(category, self.read(byte)))
        def is_octet(classification):
            return self.op("equal", self.read(octet), self.integer(classification))
        def append(value):
            return self.node("append_byte", buffer=converted, value=value)
        consume = self.branch(is_octet(2), [append(self.integer(10))], [
            self.branch(self.read(pending), [append(self.integer(13))]),
            self.branch(is_octet(1), [], [append(self.read(byte))]),
        ])
        walk = self.node("while", condition=self.op("less_than", self.read(offset),
                                                   self.node("byte_len", buffer=incoming)),
            body=self.block([
                byte, octet, consume, self.set(pending, is_octet(1)),
                self.set(binary, self.op("or", self.read(binary), is_octet(3))),
                self.set(offset, self.op("add", self.read(offset), self.integer(1))),
            ]))
        publish = self.branch(self.read(binary),
            [self.branch(self.read(strict), [self.set(status, self.integer(1))])],
            [self.branch(self.op("or", self.read(emit_empty),
                               self.op("less_than", self.integer(0), self.read(offset))),
                         [self.node("save_bytes", buffer=converted, path=self.read(target))])])
        return self.function("rewrite_line_endings", [source, target, strict, emit_empty], self.read(status), "i32",
            [incoming, converted, offset, pending, binary, status, walk,
             self.branch(self.read(pending), [append(self.integer(13))]), publish])

    def executable(self, name, source, destination, entry):
        profile = self.node("executable", name=name, function=entry)
        self.node("requirement", statement="Limit reads by command", retained=True, targets=[profile],
                  file_read_limits=[dict(parameter=source, max_bytes=CAP)])
        self.node("requirement", statement="Use the designated paths", retained=True, targets=[entry],
                  allowed_file_effects=[dict(effect="read", parameter=source),
                                        dict(effect="write", parameter=destination)])
        return profile

    def fixture(self, profile, content, code, expected):
        return self.node("requirement", statement="Keep the published result and use the output path",
                         retained=True, targets=[profile], inputs=["input", "output"], exit_code=code,
                         files=dict(setup=dict(input=list(content), output="keep"),
                                    expect=dict(input=list(content), output=list(expected))))

    def info(self, name, base, include_last=False):
        source, target = self.param("source", "path"), self.param("target", "path")
        entry = self.function(name.replace("-", "_"), [source, target], self.node("hole", ty="i32"), "i32")
        profile = self.executable(name, source, target, entry)
        fields = base["report_fields"]
        output_fields = [fields[key] for key in (*COUNTS, "last") if include_last or key != "last"]
        requirement = self.node("requirement", statement="Generate this report from the public scan",
            retained=True, targets=[entry], delegation=dict(function=base["report"], max_buffer_bytes=CAP,
               output=dict(accept=fields["accepted"], fields=output_fields)))
        self.fixture(profile, b"a\r\nb\n", 0, b"1\n1\n0\n2\n" if include_last else b"1\n1\n0\n")
        return entry, requirement

    def convert(self, name, implementation, *, strict=False, emit_empty=True):
        source, target = self.param("source", "path"), self.param("target", "path")
        result = self.invoke(implementation, self.read(source), self.read(target),
                             self.flag(strict), self.flag(emit_empty))
        entry = self.function(name.replace("-", "_"), [source, target], result, "i32")
        profile = self.executable(name, source, target, entry)
        self.fixture(profile, b"A\r\n", 0, b"A\n")
        self.fixture(profile, b"A\0", int(strict), b"keep")
        self.fixture(profile, b"", 0, b"")
        return entry, result


def initial(binary, source):
    build = Construction()
    base = build.base()
    info, delegation = build.info("line-info", base)
    convert, call = build.convert("line-rewrite", base["rewrite"])
    base["members"].extend([info, convert])
    module = build.node("module", name="line_endings", functions=base["members"],
                        exports=[base["report"], info, convert])
    build.e.requests.append(dict(op="implement_delegation", requirement=delegation))
    build.e.commit(binary, source)
    return dict(base, module=module, info=info, convert=convert, converter_call=call,
                construction_edits=len(build.e.requests) - 1)


def extend(binary, source, base, *, detailed=False, strict=False, broken_empty=False):
    graph = json.loads(source.read_bytes())
    build = Construction(graph["revision"], graph["next_id"])
    module = graph["nodes"][str(base["module"])]
    if detailed:
        projected = build.add_terminal_observation(graph, base)
        entry, delegation = build.info("line-info-last", projected, include_last=True)
        module["functions"].append(entry)
        module["exports"].append(entry)
    if strict:
        entry, _ = build.convert("line-rewrite-strict", base["rewrite"], strict=True, emit_empty=not broken_empty)
        module["functions"].append(entry)
        module["exports"].append(entry)
    build.replace(base["module"], **module)
    if detailed:
        build.e.requests.append(dict(op="implement_delegation", requirement=delegation))
    build.e.commit(binary, source)
    return len(build.e.requests) - 1
