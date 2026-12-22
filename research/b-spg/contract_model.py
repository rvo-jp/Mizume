"""Finite contract model for changing publication requests after a loan."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum, auto


@dataclass(frozen=True)
class Claim:
    issuer: str
    predicate: str
    subject: str


@dataclass(frozen=True)
class Rule:
    result: Claim
    inputs: tuple[Claim, ...]


@dataclass(frozen=True)
class Publication:
    name: str
    value: Claim
    obligations: tuple[Claim, ...]


@dataclass(frozen=True)
class Module:
    rules: tuple[Rule, ...]
    publications: tuple[Publication, ...]


@dataclass(frozen=True)
class Operation:
    name: str
    requires: tuple[Claim, ...]
    confirms: tuple[Claim, ...]
    incurs: tuple[Claim, ...] = ()


class Reply(Enum):
    CONFIRMED = auto()
    REFUSED = auto()
    UNKNOWN = auto()


@dataclass(frozen=True)
class Assessment:
    derived: frozenset[Claim]
    missing: dict[str, frozenset[Claim]]
    outstanding: frozenset[Claim]
    uncertain: frozenset[str]


class Evaluation:
    """Evaluate declared rules and confirmed observations, without adapters."""

    def __init__(self, operations, initial):
        self._operations = {operation.name: operation for operation in operations}
        if len(self._operations) != len(operations):
            raise ValueError("External operation names must be distinct")
        self._initial = frozenset(initial)
        self._replies = {}

    def _confirmed(self):
        return self._initial | {
            claim
            for name, reply in self._replies.items()
            if reply is Reply.CONFIRMED
            for claim in self._operations[name].confirms
        }

    def missing_before(self, name):
        return frozenset(self._operations[name].requires) - self._confirmed()

    def observe(self, name, reply):
        if name in self._replies:
            raise ValueError(f"Receipt already recorded for operation {name}")
        if self.missing_before(name):
            raise ValueError(f"Missing pre-operation evidence for {name}")
        self._replies[name] = reply

    def assess(self, modules, requested):
        confirmed = self._confirmed()
        exports = tuple(publication for module in modules for publication in module.publications)
        publications = {publication.name: publication for publication in exports}
        if len(publications) != len(exports):
            raise ValueError("Publication names must be distinct")
        rules = tuple(rule for module in modules for rule in module.rules)
        if any(rule.result.issuer != "local" for rule in rules):
            raise ValueError("Only observation can establish an external claim")

        selected = tuple(publications[name] for name in requested)
        needed = {
            claim
            for publication in selected
            for claim in (publication.value, *publication.obligations)
        }
        previous_size = -1
        while len(needed) != previous_size:
            previous_size = len(needed)
            for rule in rules:
                if rule.result in needed and rule.result not in confirmed:
                    needed.update(rule.inputs)

        known = needed & confirmed
        previous_size = -1
        while len(known) != previous_size:
            previous_size = len(known)
            for rule in rules:
                if rule.result in needed and set(rule.inputs) <= known:
                    known.add(rule.result)

        outstanding = {
            claim
            for name, reply in self._replies.items()
            if reply is not Reply.REFUSED
            for claim in self._operations[name].incurs
        } - confirmed
        uncertain = {name for name, reply in self._replies.items() if reply is Reply.UNKNOWN}
        return Assessment(
            derived=frozenset(known - confirmed),
            missing={
                publication.name: frozenset(
                    set((publication.value, *publication.obligations)) - known
                )
                for publication in selected
            },
            outstanding=frozenset(outstanding),
            uncertain=frozenset(uncertain),
        )



@dataclass(frozen=True)
class Readers:
    accepting: bool
    active: bool

    def next_states(self):
        if self.accepting:
            yield replace(self, accepting=False)
            if not self.active:
                yield replace(self, active=True)
        if self.active:
            yield replace(self, active=False)


def a_read_remains_possible(initial):
    pending = [initial]
    visited = set()
    while pending:
        state = pending.pop()
        if state.active:
            return True
        if state not in visited:
            visited.add(state)
            pending.extend(state.next_states())
    return False


def check_return_with_borrowed_views():
    loan = "shared-loan:epoch-1"
    borrowed = Claim("lender", "borrowed", loan)
    returned = Claim("lender", "returned", loan)
    idle = Claim("lender", "observed idle", loan)
    quiescent = Claim("lender", "sealed and drained", loan)
    old_quiescent = Claim("lender", "sealed and drained", "shared-loan:epoch-0")

    def evaluate_return(guard=()):
        operations = (
            Operation("borrow", (), (borrowed,), (returned,)),
            Operation("observe idle", (borrowed,), (idle,)),
            Operation("confirm previous epoch drained", (), (old_quiescent,)),
            Operation("confirm current epoch drained", (borrowed,), (quiescent,)),
            Operation("return", (borrowed, *guard), (returned,)),
        )
        evaluation = Evaluation(operations, ())
        evaluation.observe("borrow", Reply.CONFIRMED)
        return evaluation

    # Cancelling a request does not end an already admitted read.
    outstanding_reader = Readers(accepting=False, active=True)
    cancelled = evaluate_return()
    assert cancelled.assess((), ()).outstanding == {returned}
    cancelled.observe("return", Reply.CONFIRMED)
    assert not cancelled.assess((), ()).outstanding
    assert a_read_remains_possible(outstanding_reader)

    # An honest observation of zero readers can lose its force before return.
    observed_idle = Readers(accepting=True, active=False)
    snapshot = evaluate_return((idle,))
    snapshot.observe("observe idle", Reply.CONFIRMED)
    new_reader = Readers(accepting=True, active=True)
    assert new_reader in tuple(observed_idle.next_states())
    snapshot.observe("return", Reply.CONFIRMED)
    assert not snapshot.assess((), ()).outstanding
    assert a_read_remains_possible(new_reader)

    for accepting in (False, True):
        for active in (False, True):
            state = Readers(accepting, active)
            protected = evaluate_return((quiescent,))
            protected.observe("confirm previous epoch drained", Reply.CONFIRMED)
            assert protected.missing_before("return") == {quiescent}
            proof = Reply.CONFIRMED if not accepting and not active else Reply.REFUSED
            protected.observe("confirm current epoch drained", proof)
            can_return = not protected.missing_before("return")
            assert can_return == (not a_read_remains_possible(state))
            if can_return:
                protected.observe("return", Reply.CONFIRMED)
                assert not protected.assess((), ()).outstanding
            else:
                assert protected.assess((), ()).outstanding == {returned}


def main():
    permission = Claim("lender", "borrow permitted", "loan-1")
    borrowed = Claim("lender", "borrowed", "loan-1")
    returned = Claim("lender", "returned", "loan-1")
    earlier_return = Claim("lender", "returned", "loan-0")
    count = Claim("lender", "detached count", "edition-1")
    sheet_approval = Claim("editor", "approved", "sheet-1")
    notice_approval = Claim("editor", "approved", "notice-2")
    summary = Claim("local", "summary content", "edition-1")
    notice = Claim("local", "notice content", "edition-1")

    base = Module(
        rules=(Rule(summary, (count,)),),
        publications=(Publication("sheet", summary, (sheet_approval,)),),
    )
    completion = Module(
        rules=(Rule(notice, (summary,)),),
        publications=(Publication("notice", notice, (returned,)),),
    )
    operations = (
        Operation("borrow", (permission,), (borrowed, count), (returned,)),
        Operation("return", (borrowed,), (returned,)),
        Operation("read earlier receipt", (), (earlier_return,)),
        Operation("read return status", (borrowed,), (returned,)),
        Operation("approve amended notice", (), (notice_approval,)),
    )

    unconfirmed_acquisition = Evaluation(operations, (permission,))
    unconfirmed_acquisition.observe("borrow", Reply.UNKNOWN)
    assert unconfirmed_acquisition.assess((), ()).outstanding == {returned}
    assert unconfirmed_acquisition.assess((base,), ("sheet",)).derived == set()

    # The lender may have applied the return before its reply was lost.
    after_timeout = []
    for lender_applied_return in (False, True):
        evaluation = Evaluation(operations, (permission,))
        assert evaluation.assess((), ()).outstanding == set()
        evaluation.observe("borrow", Reply.CONFIRMED)
        sheet = evaluation.assess((base,), ("sheet",))
        assert sheet.derived == {summary}
        assert sheet.missing == {"sheet": {sheet_approval}}
        assert sheet.outstanding == {returned}

        cancelled = evaluation.assess((), ())
        assert cancelled.missing == {} and cancelled.derived == set()
        assert cancelled.outstanding == {returned}

        # Adding the completion module requires only its public contract.
        evaluation.observe("return", Reply.UNKNOWN)
        evaluation.observe("read earlier receipt", Reply.CONFIRMED)
        pending = evaluation.assess((base, completion), ("notice",))
        assert pending.derived == {summary, notice}
        assert pending.missing == {"notice": {returned}}
        assert pending.outstanding == {returned}
        assert pending.uncertain == {"return"}
        assert evaluation.assess((), ()).outstanding == {returned}
        after_timeout.append(pending)

        status = Reply.CONFIRMED if lender_applied_return else Reply.REFUSED
        evaluation.observe("read return status", status)
        checked = evaluation.assess((base, completion), ("notice",))
        if not lender_applied_return:
            assert checked.missing == {"notice": {returned}}
            assert checked.outstanding == {returned}
            continue
        assert checked.missing == {"notice": set()}
        assert checked.outstanding == set()
        assert checked.uncertain == {"return"}

        amended = replace(
            completion,
            publications=(Publication("notice", notice, (returned, notice_approval)),),
        )
        assert evaluation.assess((base, amended), ("notice",)).missing == {
            "notice": {notice_approval}
        }
        evaluation.observe("approve amended notice", Reply.CONFIRMED)
        assert evaluation.assess((base, amended), ("notice",)).missing == {"notice": set()}

    assert after_timeout[0] == after_timeout[1]
    check_return_with_borrowed_views()
    print("Publication obligations follow the selected interface; loan duties survive cancellation.")
    print("Both timeout histories agree until a matching lender receipt distinguishes them.")
    print("Returning a borrowed view requires closed admission and drained readers.")


if __name__ == "__main__":
    main()
