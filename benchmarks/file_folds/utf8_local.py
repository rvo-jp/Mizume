"""Derive and check a bounded local scan from a packed byte transition table."""

from collections import defaultdict, deque
from dataclasses import dataclass


ALL_BYTES = (1 << 256) - 1
MAX_SEQUENCE = 4


def contains(mask, byte):
    return bool((mask >> byte) & 1)


def sequences(table):
    """An accepted unit returns to state zero with its output weight."""
    def visit(state, prefix, visited):
        if len(prefix) == MAX_SEQUENCE or state in visited or state >= len(table):
            raise ValueError("the table is not a bounded sequence grammar")
        row = table[state]
        if len(row) != 256:
            raise ValueError("one table row must cover every octet")
        groups = defaultdict(int)
        for byte, code in enumerate(row):
            if code >= 0:
                groups[code] |= 1 << byte
        for code, mask in groups.items():
            weight, target = code & 3, code >> 2
            sequence = (*prefix, mask)
            if weight and target == 0:
                yield sequence, weight
            elif not weight and target > 0:
                yield from visit(target, sequence, {*visited, state})
            else:
                raise ValueError("the transition does not delimit a complete code point")

    return tuple(visit(0, (), set()))


@dataclass(frozen=True)
class LocalScan:
    starters: int
    continuation: int
    require: tuple[int, ...]
    extra_width: int
    restrictions: tuple[tuple[int, int, int], ...]
    neutral: int

    def valid(self, byte, previous):
        if not contains(self.starters | self.continuation, byte):
            return False
        continuation = any(contains(mask, prior) for mask, prior in zip(self.require, previous, strict=True))
        return contains(self.continuation, byte) == continuation and all(
            not contains(precondition, previous[distance]) or contains(allowed, byte)
            for distance, precondition, allowed in self.restrictions
        )

    def weights(self, byte):
        start = int(contains(self.starters, byte))
        return start, start + int(contains(self.extra_width, byte))

    def alphabet(self, table):
        groups = {}
        masks = (self.starters, self.continuation, *self.require, self.extra_width,
                 *(mask for _, pre, allowed in self.restrictions for mask in (pre, allowed)))
        names = []
        for byte in range(256):
            effects = (*[contains(mask, byte) for mask in masks], *[row[byte] for row in table])
            names.append(groups.setdefault(effects, len(groups)))
        representatives = [names.index(id) for id in range(len(groups))]
        return representatives, names


def derive(table):
    patterns = sequences(table)
    starter = 0
    continuation = 0
    neutral = None
    start_by_bytes = {}
    for (first, *tail), width in patterns:
        if width not in (1, 2):
            raise ValueError("the proposed decoder has an unsupported output width")
        for byte in range(256):
            if contains(first, byte):
                options = (tuple(tail), width)
                if byte in start_by_bytes and start_by_bytes[byte] != options:
                    raise ValueError("the lead byte does not determine continuation bounds")
                start_by_bytes[byte] = options
                if not tail and width == 1 and neutral is None:
                    neutral = byte
        starter |= first
        for allowed in tail:
            continuation |= allowed
    if neutral is None or starter & continuation:
        raise ValueError("this plan needs disjoint lead and continuation bytes and a single-byte code point")

    require = [0] * (MAX_SEQUENCE - 1)
    restrictions = defaultdict(int)
    extra = 0
    for byte, (tail, width) in start_by_bytes.items():
        for position, allowed in enumerate(tail):
            require[position] |= 1 << byte
            if allowed != continuation:
                restrictions[position, allowed] |= 1 << byte
        if width == 2:
            extra |= 1 << byte
    return LocalScan(starter, continuation, tuple(require), extra,
                     tuple((offset, lead, ranges) for (offset, ranges), lead in sorted(restrictions.items())), neutral)


def prove(table, local):
    """Check validity and accumulated outputs for every finite input word."""
    alphabet, class_of = local.alphabet(table)
    size = len(alphabet)
    neutral = class_of[local.neutral]
    initial = (0, (neutral,) * (MAX_SEQUENCE - 1))
    total = {initial: (0, 0)}
    pending = deque([initial])
    endings = {}
    steps = 0
    while pending:
        state, prior = key = pending.popleft()
        previous = [alphabet[index] for index in prior]
        at_end = local.valid(local.neutral, previous)
        delta = total[key]
        if at_end != (state == 0) or (at_end and delta != (0, 0)):
            raise ValueError("the local plan changes the interpretation of an input ending")
        if endings.setdefault(prior, state) != state:
            raise ValueError("the final bytes do not identify the resumable state")
        for class_id, byte in enumerate(alphabet):
            code = table[state][byte]
            possible = local.valid(byte, previous)
            steps += 1
            if possible != (code >= 0):
                raise ValueError("the local plan changes which byte first fails")
            if not possible:
                continue
            local_points, local_units = local.weights(byte)
            width = code & 3
            diff = (delta[0] + int(width != 0) - local_points, delta[1] + width - local_units)
            reached = (code >> 2, (class_id, *prior[:-1]))
            if reached in total:
                if diff != total[reached]:
                    raise ValueError("the local plan changes accepted counts")
            else:
                total[reached] = diff
                pending.append(reached)
    resume = [-1] * (size**(MAX_SEQUENCE - 1))
    for previous, state in endings.items():
        index = 0
        for class_id in previous:
            index = index * size + class_id
        resume[index] = state
    return dict(mode_count=len(table), classes=size, mode_history_states=len(total),
                checked_class_transitions=steps, class_of=class_of, resumable=resume)


def intervals(mask):
    result = []
    byte = 0
    while byte < 256:
        if not contains(mask, byte):
            byte += 1
            continue
        end = byte
        while end < 255 and contains(mask, end + 1):
            end += 1
        result.append((byte, end))
        byte = end + 1
    return result


def predicate(mask):
    def range_term(low, high):
        if low == high:
            return f"((v) == {low})"
        if low == 0:
            return f"((v) <= {high})"
        if high == 255:
            return f"((v) >= {low})"
        return f"(((v) >= {low}) & ((v) <= {high}))"

    if mask == ALL_BYTES:
        return "((v) == (v))"
    if not mask:
        return "((v) != (v))"
    return "(" + " | ".join(range_term(*pair) for pair in intervals(mask)) + ")"


def emit_header(path, table, local, evidence):
    lines = ["/* Generated from certified local byte classes. */", "#include <stdint.h>"]
    test = dict(STARTS=local.starters, CONTINUES=local.continuation, EXTRA=local.extra_width,
                KNOWN=local.starters | local.continuation)
    test.update({f"NEEDS_{position+1}": mask for position, mask in enumerate(local.require)})
    clauses = ["KNOWN(v)", "(CONTINUES(v) == (NEEDS_1(a) | NEEDS_2(b) | NEEDS_3(c)))"]
    for index, (offset, lead, valid) in enumerate(local.restrictions):
        trigger, permits = f"RESTRICT_{index}", f"PERMITS_{index}"
        test[trigger], test[permits] = lead, valid
        clauses.append(f"(({trigger}({'abc'[offset]}) == 0) | {permits}(v))")
    lines.extend(f"#define {name}(v) {predicate(mask)}" for name, mask in test.items())
    lines.append("#define VALID_NEXT(v, a, b, c) (" + " & ".join(clauses) + ")")
    lines.append(f"enum {{ class_count = {evidence['classes']}, neutral = {local.neutral} }};")
    fmt = lambda row: ", ".join(str(value) for value in row)
    lines.append("static const int16_t original[][256] = {" + ",\n".join(
        "{" + fmt(row) + "}" for row in table) + "};")
    lines.append("static const uint8_t classes[256] = {" + fmt(evidence["class_of"]) + "};")
    lines.append("static const int16_t modes[] = {" + fmt(evidence["resumable"]) + "};")
    path.write_text("\n".join(lines) + "\n")
