"""Compact input for the experimental finite report constructor."""

from collections import Counter
from dataclasses import asdict
import json

from .report_definition import Edge, Machine, Observation


def ranges(members):
    intervals = []
    for byte in members:
        if intervals and intervals[-1][1] + 1 == byte:
            intervals[-1][1] = byte
        else:
            intervals.append([byte, byte])
    return intervals


def encode_edge(edge):
    return dict(next=int(edge.next)) | (dict(events=dict(edge.events)) if edge.events else {})


def encode(machine, observations, *, consume_invalid, error_at_offender, capacity, limit, example):
    rows = []
    for edges in machine.rows:
        fallback, _ = Counter(edges).most_common(1)[0]
        clauses = {}
        for byte, edge in enumerate(edges):
            if edge != fallback:
                clauses.setdefault(edge, []).append(byte)
        rows.append(dict(default=encode_edge(fallback),
                         when=[dict(bytes=ranges(members), **encode_edge(edge))
                               for edge, members in clauses.items()]))
    sample, expected = example
    defaults = asdict(Observation("", ""))
    return dict(rows=rows,
        endings=[dict(accept=accept) | (dict(events=dict(events)) if events else {})
                 for accept, events in machine.endings],
        observations=[{key: value for key, value in asdict(item).items() if value != defaults[key]}
                      for item in observations],
        input=dict(buffer=capacity, maximum=limit),
        output=dict(report_invalid=consume_invalid, error_at_offender=error_at_offender),
        example=dict(bytes=list(sample), report=expected))


def decode_edge(raw, modes):
    if type(raw["next"]) is not int or not 0 <= raw["next"] < modes:
        raise ValueError("a transition must lead to a known mode")
    events = raw.get("events", {})
    if any(not key or type(weight) is not int or not 1 <= weight <= 3 for key, weight in events.items()):
        raise ValueError("a named transition event must have a weight of one to three")
    return Edge(raw["next"], tuple(sorted(events.items())))


def decode(spec):
    if not 1 <= len(spec["rows"]) == len(spec["endings"]) <= 64:
        raise ValueError("declare the same valid number of byte and ending rules")
    modes = len(spec["rows"])
    rows = []
    for row in spec["rows"]:
        fallback = decode_edge(row["default"], modes)
        states = [fallback] * 256
        covered = set()
        for clause in row.get("when", []):
            edge = decode_edge(clause, modes)
            for low, high in clause["bytes"]:
                if type(low) is not int or type(high) is not int or not 0 <= low <= high < 256:
                    raise ValueError("select an inclusive byte range from 0 to 255")
                for byte in range(low, high + 1):
                    if byte in covered:
                        raise ValueError(f"overlapping byte rules for mode {len(rows)}, octet {byte}")
                    covered.add(byte)
                    states[byte] = edge
        rows.append(tuple(states))
    endings = []
    for ending in spec["endings"]:
        if type(ending["accept"]) is not bool:
            raise ValueError("the ending decision is Boolean")
        events = decode_edge(dict(next=0, events=ending.get("events", {})), modes).events
        endings.append((ending["accept"], events))
    observations = tuple(Observation(**item) for item in spec["observations"])
    if len({obs.name for obs in observations}) != len(observations):
        raise ValueError("duplicate observed fields")
    if any(obs.kind not in ("valid", "count", "start", "end", "error") for obs in observations):
        raise ValueError("unknown observation kind")
    if sum(obs.kind == "valid" for obs in observations) != 1:
        raise ValueError("declare one Boolean validity observation")
    return Machine(tuple(rows), tuple(endings)), observations, dict(
        consume_invalid=spec["output"]["report_invalid"],
        error_at_offender=spec["output"]["error_at_offender"],
        capacity=spec["input"]["buffer"], limit=spec["input"]["maximum"],
        example=(bytes(spec["example"]["bytes"]), spec["example"]["report"]))


def wire_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
