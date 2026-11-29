"""Prototype for constructing a file report from events and declared observations."""

from dataclasses import dataclass

from benchmarks.file_folds.derive_coupled_join import function, get, record_value
from benchmarks.file_folds.derive_finite_join import condition
from benchmarks.support import GraphEdits


@dataclass(frozen=True)
class Edge:
    next: int
    events: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class Machine:
    rows: tuple[tuple[Edge, ...], ...]
    endings: tuple[tuple[bool, tuple[tuple[str, int], ...]], ...]


@dataclass(frozen=True)
class Observation:
    name: str
    kind: str
    event: str = ""
    start: str = ""
    skip_first: bool = False
    on_failure: int = -1
    after: str = ""

    def past(self):
        return self.event if self.skip_first else self.after


@dataclass
class Prior:
    snapshot: dict
    anchors: dict
    owned: set


@dataclass
class Prepared:
    edits: GraphEdits
    function: int
    fields: dict
    offset_policy: int | None
    anchors: dict


class Assemble:
    def __init__(self, prior=None):
        self.prior = prior
        self.anchors = {}
        self.e = GraphEdits() if prior is None else GraphEdits(
            prior.snapshot["revision"], prior.snapshot["next_id"])
        if prior is not None:
            for id in sorted(prior.owned - set(prior.anchors.values())):
                self.e.requests.append(dict(op="remove", id=id))

    def anchor(self, key, kind, **fields):
        if self.prior is not None and key in self.prior.anchors:
            id = self.prior.anchors[key]
            node = self.prior.snapshot["nodes"][str(id)]
            if node["kind"] != kind:
                raise ValueError("the saved declaration does not identify the expected kind")
            if kind == "requirement":
                if any(node.get(field) != value for field, value in fields.items()):
                    raise ValueError("the declared revision changes a retained requirement")
            else:
                self.e.requests.append(dict(op="replace", id=id, node=dict(kind=kind, **fields)))
        else:
            id = self.e.node(kind, **fields)
        self.anchors[key] = id
        return id

    def literal(self, value):
        return self.e.node("bool", value=value) if isinstance(value, bool) else self.e.integer(value)

    def bindings(self, kind, fields):
        return {name: self.e.node(kind, name=name, ty=ty) for name, ty in fields.items()}

    def local(self, name, val, ty="i32"):
        return self.e.node("let", name=name, ty=ty, value=val)

    def assign(self, binding, value):
        return self.e.node("set", binding=binding, value=value)

    def invoke(self, target, *args):
        return self.e.node("call", function=target, args=list(args))

    def binary(self, op, left, right):
        return self.e.binary(op, left, right)

    def eq(self, binding, value):
        return self.binary("equal", self.e.read(binding), self.literal(value))

    def branch(self, expression, yes, no=()):
        return condition(self.e, expression, yes, no)

    def layout(self, name, fields, *, public=False):
        if public:
            members = {key: self.anchor(f"result/{key}", "record_field", name=key, ty=ty)
                       for key, ty in fields.items()}
            record = self.anchor("result", "record_type", name=name, fields=list(members.values()))
        else:
            members = self.bindings("record_field", fields)
            record = self.e.node("record_type", name=name, fields=list(members.values()))
        return {"record": record}, members

    def public_function(self, key, name, parameters, result, ty):
        body = self.e.node("block", statements=[])
        return self.anchor(key, "function", name=name, params=parameters, returns=ty,
                           result=result, body=body)

    def value(self, ty, layout, values):
        return record_value(self.e, ty["record"], layout.values(), values)


def observe_slots(observations):
    slots = {"mode": 0, "offset": 0}
    for observation in observations:
        key = f"value_{observation.name}"
        if observation.kind == "valid":
            continue
        slots[key] = 0 if observation.kind == "count" else -1
        if observation.start:
            slots[f"begin_{observation.start}"] = -1
        if observation.past():
            slots[f"seen_{observation.past()}"] = False
    return slots


def packet(events, mode, event_shift, modes):
    if not 0 <= mode < modes:
        raise ValueError("transition leaving the declared modes")
    coded = mode
    used = set()
    for event, weight in events:
        if event in used or not 0 < weight <= 3:
            raise ValueError("an event must have one weight between 1 and 3")
        used.add(event)
        coded |= weight << event_shift[event]
    return coded


def bit_slice(a, binding, offset, width):
    result = a.e.read(binding)
    come_to_top = 32 - (width + offset)
    if come_to_top:
        shift = -(1 << 31) if come_to_top == 31 else 1 << come_to_top
        result = a.binary("multiply", result, a.literal(shift))
    return a.binary("logical_shift_right", result, a.literal(32 - width))


def event_observers(a, slots, observations, action, bits, *, eof):
    """Use one event definition to generate named measurements at byte or EOF."""
    events = sorted({name for obs in observations for name in (obs.event, obs.start, obs.past()) if name})
    selected = {name: a.local(name, bit_slice(a, action, bits[name], 2)) for name in events}
    read = a.e.read
    statements = list(selected.values())
    offset = slots["offset"]
    starts = {obs.start for obs in observations if obs.start}
    for start in sorted(starts):
        statements.append(a.branch(
            a.binary("less_than", a.literal(0), read(selected[start])),
            [a.assign(slots[f"begin_{start}"], read(offset))]))
    if not eof:
        statements.append(a.assign(offset, a.binary("add", read(offset), a.literal(1))))
    closes = {}
    for obs in observations:
        if obs.kind == "valid":
            continue
        closes.setdefault(obs.event, []).append(obs)
    def occurs(event):
        return a.binary("less_than", a.literal(0), read(selected[event]))

    for event, subscribers in closes.items():
        assignments = []
        for obs in subscribers:
            slot = slots[f"value_{obs.name}"]
            if obs.kind == "count":
                value = a.binary("add", read(slot), read(selected[event]))
            elif obs.kind == "start":
                value = read(slots[f"begin_{obs.start}"])
            elif obs.kind == "end":
                value = read(offset)
            elif obs.kind == "error":
                value = read(offset) if eof else a.binary("subtract", read(offset), a.literal(1))
            else:
                raise ValueError(f"unsupported observation {obs.kind}")
            assign = a.assign(slot, value)
            past = obs.past()
            assignments.append(a.branch(read(slots[f"seen_{past}"]), [assign]) if past else assign)
        statements.append(a.branch(occurs(event), assignments))
    for event in sorted({obs.past() for obs in observations if obs.past()}):
        flag = slots[f"seen_{event}"]
        statements.append(a.branch(occurs(event), [a.assign(flag, a.literal(True))]))
    return statements


def prepare(machine, observations, *, consume_invalid, error_at_offender, capacity, limit,
            example, prior=None, file_fields=None):
    if any(obs.skip_first and obs.after for obs in observations):
        raise ValueError("declare one preceding event condition per observation")
    a = Assemble(prior)
    e = a.e
    defaults = observe_slots(observations)
    kinds = {name: "bool" if isinstance(value, bool) else "i32" for name, value in defaults.items()}
    report_types = {obs.name: "bool" if obs.kind == "valid" else "i32" for obs in observations}
    valid_field, = (obs.name for obs in observations if obs.kind == "valid")
    always = "reportable"
    while always in report_types:
        always = f"_{always}"
    if consume_invalid:
        report_types[always] = "bool"
    state, state_fields = a.layout("ScanState", kinds)
    report, report_fields = a.layout("FileReport", report_types, public=True)
    state_parameter = e.node("parameter", name="input_state", ty=state)
    byte = e.node("parameter", name="octet", ty="i32")

    def locals_from(parameter):
        return {name: a.local(name, get(e, parameter, id), kinds[name]) for name, id in state_fields.items()}

    def seeded(regs):
        return a.value(state, state_fields, (e.read(regs[name]) for name in defaults))

    modes = len(machine.rows)
    mode_bits = (modes - 1).bit_length() or 1
    events = sorted({name for row in machine.rows for edge in row for name, _ in edge.events} |
                    {name for _, ending in machine.endings for name, _ in ending} |
                    {name for obs in observations for name in (obs.event, obs.start, obs.past()) if name})
    bits = {event: mode_bits + 2 * i for i, event in enumerate(events)}
    if modes < 1 or modes > 64 or len(machine.endings) != modes or any(len(row) != 256 for row in machine.rows):
        raise ValueError("a report needs complete byte and EOF rules over at most 64 modes")
    if mode_bits + 2 * len(bits) > 31:
        raise ValueError("the prototype has exhausted one action word")
    if not 0 < capacity <= limit < 2**31:
        raise ValueError("invalid bounded file capacity")

    regs = locals_from(state_parameter)
    action = a.local("action", a.literal(0))
    derived = []
    for mode, edges in enumerate(machine.rows):
        column = [packet(edge.events, edge.next, bits, modes) for edge in edges]
        select = e.node("i32_table", index=e.read(byte), values=column, default=0)
        derived.append(a.branch(a.eq(regs["mode"], mode), [a.assign(action, select)]))
    derived.extend(event_observers(a, regs, observations, action, bits, eof=False))
    derived.append(a.assign(regs["mode"], bit_slice(a, action, 0, mode_bits)))
    step = function(e, "observe_byte", [state_parameter, byte], seeded(regs), state,
                    statements=[*regs.values(), action, *derived])

    initial = function(e, "initial", [], a.value(state, state_fields, map(a.literal, defaults.values())), state)
    final_state = e.node("parameter", name="state", ty=state)
    regs = locals_from(final_state)
    ok = a.local("accepted", a.literal(False), "bool")
    action = a.local("eof", a.literal(0))
    derived = []
    for mode, (accept, events) in enumerate(machine.endings):
        if accept or events:
            packed = packet(events, mode, bits, modes)
            derived.append(a.branch(a.eq(regs["mode"], mode),
                [a.assign(ok, a.literal(accept)), a.assign(action, a.literal(packed))]))
    # An EOF rule has the same event semantics and consumes no byte.
    if any(events for _, events in machine.endings):
        derived.extend(event_observers(a, regs, observations, action, bits, eof=True))
    values = {}
    choice = None
    choice_binding = None
    if any(obs.kind == "error" for obs in observations):
        choice = a.literal(error_at_offender)
        choice_binding = a.local("on_offender", choice, "bool")
        derived.append(choice_binding)
    for obs in observations:
        if obs.kind == "valid":
            values[obs.name] = e.read(ok)
            continue
        result = a.local(f"out_{obs.name}", a.literal(obs.on_failure))
        derived.append(result)
        if obs.kind == "error":
            invalid = e.read(regs[f"begin_{obs.start}"])
            offender = regs[f"value_{obs.name}"]
            later = a.binary("and", e.read(choice_binding),
                             a.binary("less_than", a.literal(-1), e.read(offender)))
            derived.append(a.branch(e.read(ok), [], [
                a.branch(later, [a.assign(result, e.read(offender))], [a.assign(result, invalid)])
            ]))
        else:
            derived.append(a.branch(e.read(ok), [a.assign(result, e.read(regs[f"value_{obs.name}"]))]))
        values[obs.name] = e.read(result)
    if consume_invalid:
        values[always] = a.literal(True)
    finish = function(e, "finish", [final_state], a.value(report, report_fields, values.values()), report,
                      statements=[*regs.values(), ok, action, *derived])

    seed = e.node("parameter", name="seed", ty=state)
    view = e.node("parameter", name="view", ty="byte_view")
    walk = function(e, "walk", [seed, view], e.node("hole", ty=state), state)
    view = a.anchor("view parameter", "parameter", name="data", ty="byte_view")
    semantic = a.public_function("byte report", "inspect_bytes", [view],
                                a.invoke(finish, a.invoke(walk, a.invoke(initial), e.read(view))), report)
    src, dst = [a.anchor(name, "parameter", name=name, ty="path") for name in ("input", "output")]
    entry = a.public_function("file report", "inspect_file", [src, dst], e.node("hole", ty="i32"), "i32")
    a.anchor("module", "module", name="byte_report", functions=[initial, step, finish, walk, semantic, entry],
             exports=[semantic, entry])
    e.requests.append(dict(op="set_entry", entry=entry))
    guard = report_fields[always if consume_invalid else valid_field]
    names = file_fields if file_fields is not None else [obs.name for obs in observations if obs.kind != "valid"]
    fields = [report_fields[name] for name in names]
    delegation = a.anchor("output layout", "requirement", statement="Derive executable output from the byte report",
        retained=True, targets=[entry], delegation=dict(function=semantic, max_buffer_bytes=capacity,
                                                        output=dict(accept=guard, fields=fields)))
    a.anchor("effects", "requirement", statement="Limit file reads and outputs to the declared paths", retained=True,
        targets=[entry], file_read_limits=[dict(parameter=src, max_bytes=limit)],
        allowed_file_effects=[dict(effect="read", parameter=src), dict(effect="write", parameter=dst)])
    sample, expected = example
    try:
        spool = sample.decode("utf-8")
    except UnicodeDecodeError:
        spool = list(sample)
    a.anchor("file example", "requirement", statement="Keep the approved file observation", retained=True,
        targets=[entry], inputs=["input", "output"], exit_code=0, files=dict(
            setup=dict(input=spool), expect=dict(output="".join(f"{value}\n" for value in expected))))
    e.requests.extend((dict(op="implement_byte_fold", function=walk, update=step),
                       dict(op="implement_delegation", requirement=delegation)))
    return Prepared(e, semantic, report_fields, choice, a.anchors)


def assemble(binary, graph, machine, observations, **settings):
    prepared = prepare(machine, observations, **settings)
    prepared.edits.commit(binary, graph)
    return prepared.function, prepared.fields, prepared.offset_policy, len(prepared.edits.requests) - 1
