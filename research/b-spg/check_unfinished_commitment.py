"""Explore refinement of a draft while an external reservation is in flight."""

from collections import deque
from dataclasses import dataclass, replace
from enum import Enum, auto
from itertools import product


class Room(Enum):
    NORTH = auto()
    SOUTH = auto()


class Layout(Enum):
    ROWS = auto()
    CIRCLE = auto()


Plan = tuple[Room, Layout]
ALL = frozenset(product(Room, Layout))
NORTH = frozenset(plan for plan in ALL if plan[0] is Room.NORTH)
SOUTH = ALL - NORTH
CIRCLE = frozenset(plan for plan in ALL if plan[1] is Layout.CIRCLE)
DRAFTS = {
    "north": (NORTH,),
    "circle": (NORTH, CIRCLE),
    "conflict": (NORTH, SOUTH),
    "south": (SOUTH,),
    "open": (),
}


class Local(Enum):
    PENDING = auto()
    CONFIRMED = auto()
    CLOSING = auto()
    CLOSED = auto()


class Venue(Enum):
    UNSENT = auto()
    QUEUED = auto()
    HELD = auto()
    SEALED = auto()


@dataclass(frozen=True)
class Attempt:
    room: Room
    local: Local = Local.PENDING
    venue: Venue = Venue.UNSENT


@dataclass(frozen=True)
class State:
    draft: str = "north"
    attempts: tuple[Attempt, ...] = ()
    publication: tuple[int, Plan] | None = None


def revise_attempt(state, number, **changes):
    attempts = list(state.attempts)
    attempts[number] = replace(attempts[number], **changes)
    return replace(state, attempts=tuple(attempts))


def assess(draft, journal):
    """Derive permitted work without access to the venue's state."""
    plans = ALL.intersection(*DRAFTS[draft])
    rooms = {room for room, _ in plans}
    new_room = None
    if len(rooms) == 1 and all(local is Local.CLOSED for _, local in journal):
        (new_room,) = rooms
    publishable = [
        (number, plan)
        for number, (room, local) in enumerate(journal)
        if local is Local.CONFIRMED
        for plan in sorted(plans, key=lambda p: (p[0].value, p[1].value))
        if plan[0] == room
    ]
    return new_room, publishable


def successors(state, *, absence_closes=False, close_without_intent=False):
    if state.publication is not None:
        return

    for draft in DRAFTS:
        if draft != state.draft:
            yield f"edit to {draft}", replace(state, draft=draft)

    _, journal, _ = observe(state)
    new_room, publishable = assess(state.draft, journal)
    if new_room is not None and len(state.attempts) < 2:
        yield f"record intent for {new_room.name}", replace(
            state, attempts=state.attempts + (Attempt(new_room),)
        )
    for number, plan in publishable:
        yield f"publish {plan[0].name}/{plan[1].name}", replace(
            state, publication=(number, plan)
        )

    # The venue executes or reports operations independently of draft edits.
    # An attempt number stands for an immutable, non-reused provider request.
    for n, attempt in enumerate(state.attempts):
        local, venue = attempt.local, attempt.venue
        if venue is Venue.UNSENT:
            yield f"send {n}", revise_attempt(state, n, venue=Venue.QUEUED)
        if venue is Venue.QUEUED:
            yield f"venue accepts {n}", revise_attempt(state, n, venue=Venue.HELD)
        if local is Local.PENDING and venue is Venue.HELD:
            yield f"observe acceptance of {n}", revise_attempt(state, n, local=Local.CONFIRMED)
        if local in (Local.PENDING, Local.CONFIRMED):
            yield f"record close intent for {n}", revise_attempt(state, n, local=Local.CLOSING)
        if local is Local.CLOSING or (close_without_intent and local is Local.CONFIRMED):
            if venue is not Venue.SEALED:
                yield f"venue seals {n}", revise_attempt(state, n, venue=Venue.SEALED)
        if local is Local.CLOSING and venue is Venue.SEALED:
            yield f"observe seal of {n}", revise_attempt(state, n, local=Local.CLOSED)
        if absence_closes and local is Local.CLOSING and venue in (Venue.UNSENT, Venue.QUEUED):
            yield f"treat no current hold as seal of {n}", revise_attempt(state, n, local=Local.CLOSED)


def observe(state, *, hide_pending=False):
    """The restart snapshot and what has already been publicly confirmed."""
    journal = tuple(
        (a.room, a.local) for a in state.attempts
        if not hide_pending or a.local is not Local.PENDING
    )
    return state.draft, journal, state.publication


def explore(**weakenings):
    initial = State()
    paths = {initial: ()}
    queue = deque([initial])
    while queue:
        state = queue.popleft()
        for label, next_state in successors(state, **weakenings):
            if next_state in paths:
                continue
            paths[next_state] = (*paths[state], label)
            queue.append(next_state)
    return paths


def double_booking(state):
    return sum(a.venue is Venue.HELD for a in state.attempts) > 1


def bad_publication(state):
    if state.publication is None:
        return False
    number, plan = state.publication
    attempt = state.attempts[number]
    return attempt.venue is not Venue.HELD or attempt.room != plan[0] or not all(
        plan in constraint for constraint in DRAFTS[state.draft]
    )


def follow(state, *steps):
    for step in steps:
        state = dict(successors(state))[step]
    return state


def main():
    paths = explore()
    assert not any(double_booking(s) or bad_publication(s) for s in paths)
    held = follow(State(), "record intent for NORTH", "send 0", "venue accepts 0")
    circle = follow(held, "edit to circle", "observe acceptance of 0", "publish NORTH/CIRCLE")
    assert circle.publication == (0, (Room.NORTH, Layout.CIRCLE))

    revised = follow(
        held, "edit to south", "record close intent for 0", "venue seals 0", "observe seal of 0"
    )
    south = follow(
        revised, "record intent for SOUTH", "send 1", "venue accepts 1",
        "observe acceptance of 1", "publish SOUTH/ROWS",
    )
    assert south.publication == (1, (Room.SOUTH, Layout.ROWS))
    assert not any(s.publication and s.draft == "conflict" for s in paths)

    held_without_reply = State("south", (Attempt(Room.NORTH, venue=Venue.HELD),))
    unsent = State("south", (Attempt(Room.NORTH),))
    fresh = State("south")
    assert all(s in paths for s in (held_without_reply, unsent, fresh))
    assert observe(held_without_reply) == observe(unsent)
    assert observe(held_without_reply) != observe(fresh)
    assert observe(held_without_reply, hide_pending=True) == observe(fresh, hide_pending=True)
    assert not any(label.startswith("record intent for SOUTH") for label, _ in successors(held_without_reply))
    assert any(label == "record intent for SOUTH" for label, _ in successors(fresh))

    confirmed = follow(held, "observe acceptance of 0")
    early_approval = follow(confirmed, "publish NORTH/ROWS").publication
    changed_draft = follow(confirmed, "edit to south")
    assert not any(label.startswith("publish") for label, _ in successors(changed_draft))
    assert bad_publication(replace(changed_draft, publication=early_approval))

    weak_absence = next(
        trace for s, trace in explore(absence_closes=True).items()
        if len({attempt.room for attempt in s.attempts if attempt.venue is Venue.HELD}) > 1
    )
    weak_close = next(trace for s, trace in explore(close_without_intent=True).items() if bad_publication(s))
    print(f"Explored {len(paths)} states with durable start/close intents without an unsafe publication or double booking.")
    print("Confirmed reply lost and not sent have the same snapshot until reconciliation.")
    print("An absent hold is not a seal:", " → ".join(weak_absence))
    print("Closing without recording intent leaves a stale authorization:", " → ".join(weak_close))


if __name__ == "__main__":
    main()
