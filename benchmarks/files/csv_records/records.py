"""Derive counts and byte spans from a shared CSV record language."""

from enum import IntEnum
from dataclasses import dataclass

from .observables import Machine


class Mode(IntEnum):
    RECORD = 0
    FIELD = 1
    TEXT = 2
    QUOTED = 3
    CLOSED = 4
    CR = 5
    EMPTY_CR = 6
    INVALID = 7


BEGIN, END, QUOTED_LF, PHYSICAL_BLANK = 1, 2, 4, 8
QUOTE, COMMA, CR, LF = map(ord, '",\r\n')


def transition(mode, byte, keep_blank):
    if mode == Mode.INVALID:
        return mode, 0
    if mode == Mode.QUOTED:
        return (Mode.CLOSED if byte == QUOTE else mode), QUOTED_LF if byte == LF else 0
    if mode in (Mode.CR, Mode.EMPTY_CR):
        if byte != LF:
            return Mode.INVALID, 0
        if mode == Mode.EMPTY_CR:
            return Mode.RECORD, PHYSICAL_BLANK | (END if keep_blank else 0)
        return Mode.RECORD, END
    begin = BEGIN if mode == Mode.RECORD else 0
    if byte == CR:
        return (Mode.EMPTY_CR, PHYSICAL_BLANK | (BEGIN if keep_blank else 0)) if begin else (Mode.CR, 0)
    if byte == LF:
        return Mode.RECORD, (PHYSICAL_BLANK | ((BEGIN | END) if keep_blank else 0)) if begin else END
    if byte == COMMA:
        return Mode.FIELD, begin
    if byte == QUOTE:
        if mode in (Mode.RECORD, Mode.FIELD, Mode.CLOSED):
            return Mode.QUOTED, begin
        return Mode.INVALID, 0
    return (Mode.INVALID, 0) if mode == Mode.CLOSED else (Mode.TEXT, begin)


def grammar(keep_blank):
    rows = tuple(tuple(transition(mode, byte, keep_blank) for byte in range(256)) for mode in Mode)
    return Machine(rows, (0, END, END, None, END, None, None, None))


@dataclass
class Effect:
    mode: Mode
    count: int = 0
    latest_start: int | None = None
    last_begin: int | None = None
    last_end: int | None = None

    def apply(self, action, position, end_position):
        if action & BEGIN:
            self.latest_start = position
        if action & END:
            self.count += 1
            self.last_begin, self.last_end = self.latest_start, end_position

    def join(self, part):
        if part.last_end is not None:
            self.last_begin = self.latest_start if part.last_begin is None else part.last_begin
            self.last_end = part.last_end
        if part.latest_start is not None:
            self.latest_start = part.latest_start
        self.count += part.count
        self.mode = part.mode


def summary(machine, data, offset, mode):
    effect = Effect(mode)
    for index, byte in enumerate(data, offset):
        effect.mode, action = machine.transitions[effect.mode][byte]
        effect.apply(action, index, index + 1)
    return effect


def scan(machine, data, cuts):
    effect = Effect(machine.initial)
    for start, end in zip(cuts, cuts[1:]):
        effects = [summary(machine, data[start:end], start, mode) for mode in range(len(machine.transitions))]
        effect.join(effects[effect.mode])
    final = machine.final[effect.mode]
    if final is None:
        return None
    effect.apply(final, len(data), len(data))
    assert effect.last_end is None or effect.last_begin is not None
    return effect.count, (effect.last_begin, effect.last_end)
