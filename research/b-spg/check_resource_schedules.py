"""Compare resource-admission rules for finite, deterministic stage graphs."""

from dataclasses import dataclass, replace
from functools import cache
from itertools import product


Stage = tuple[int, int]
State = tuple[int, ...]


@dataclass(frozen=True)
class Program:
    held: tuple[tuple[int, ...], ...]
    prerequisites: tuple[tuple[Stage, Stage], ...] = ()


@dataclass(frozen=True)
class ResourceDomain:
    pool_for_job: tuple[int, ...]
    capacity: tuple[int, ...]


def next_steps(program: Program, domain: ResourceDomain, current: State):
    held_per_pool = [0] * len(domain.capacity)
    for job, phase in enumerate(current):
        held_per_pool[domain.pool_for_job[job]] += program.held[job][phase]

    for job, phase in enumerate(current):
        new_phase = phase + 1
        if new_phase == len(program.held[job]):
            continue
        blocked = any(
            current[dep_job] < dep_phase
            for (dep_job, dep_phase), after in program.prerequisites
            if after == (job, new_phase)
        )
        if blocked:
            continue
        pool = domain.pool_for_job[job]
        extra = program.held[job][new_phase] - program.held[job][phase]
        if held_per_pool[pool] + extra <= domain.capacity[pool]:
            yield (*current[:job], new_phase, *current[job + 1:])


def derive_completion(program, domain):
    """Create a completion query scoped to one program and resource domain."""
    finished = tuple(len(phases) - 1 for phases in program.held)

    @cache
    def complete_from(current):
        if current == finished:
            return ()
        for following in next_steps(program, domain, current):
            rest = complete_from(following)
            if rest is not None:
                return (following, *rest)
        return None

    return complete_from


def complete_orders(program, domain):
    """Independent oracle over all full interleavings and their prefixes."""
    jobs = range(len(program.held))
    finished = tuple(len(phases) - 1 for phases in program.held)
    for order in product(jobs, repeat=sum(finished)):
        if tuple(order.count(job) for job in jobs) != finished:
            continue

        positions = {}
        prefixes = [(0,) * len(jobs)]
        for job in order:
            current = list(prefixes[-1])
            current[job] += 1
            positions[job, current[job]] = len(positions)
            prefixes.append(tuple(current))

        if any(positions[before] >= positions[after] for before, after in program.prerequisites):
            continue
        if any(
            sum(program.held[job][current[job]] for job in jobs if domain.pool_for_job[job] == pool)
            > capacity
            for current in prefixes
            for pool, capacity in enumerate(domain.capacity)
        ):
            continue
        yield positions, prefixes


def compare(program, domain):
    realizable = {state for _, prefixes in complete_orders(program, domain) for state in prefixes}
    complete = derive_completion(program, domain)
    initial = (0,) * len(program.held)
    reached = {initial}
    pending = [initial]
    while pending:
        state = pending.pop()
        assert (complete(state) is not None) == (state in realizable)
        for step in next_steps(program, domain, state):
            if step not in reached:
                reached.add(step)
                pending.append(step)
    return len(reached)


def main():
    memory_profile = (0, 1, 2, 0)
    program = Program((memory_profile,) * 3)
    shared = ResourceDomain((0, 0, 0), (3,))
    complete = derive_completion(program, shared)
    assert complete((0, 0, 0)) is not None
    assert complete((1, 1, 0)) is not None
    assert (1, 1, 1) in tuple(next_steps(program, shared, (1, 1, 0)))
    assert complete((1, 1, 1)) is None

    # Every pair of events from different jobs can occur in either order.
    orders = [positions for positions, _ in complete_orders(program, shared)]
    for left, right in product(orders[0], repeat=2):
        if left[0] != right[0]:
            assert {positions[left] < positions[right] for positions in orders} == {False, True}
    for job in range(3):
        both_open = tuple(0 if index == job else 1 for index in range(3))
        assert complete(both_open) is not None

    enlarged = replace(shared, capacity=(4,))
    split = ResourceDomain((0, 0, 1), (3, 3))
    assert derive_completion(program, enlarged)((1, 1, 1)) is not None
    assert derive_completion(program, split)((1, 1, 1)) is not None

    two_jobs = Program((memory_profile,) * 2)
    borrowed = replace(two_jobs, prerequisites=(((0, 1), (1, 1)), ((1, 3), (0, 3))))
    tight = ResourceDomain((0, 0), (2,))
    assert derive_completion(two_jobs, tight)((0, 0)) is not None
    assert derive_completion(borrowed, tight)((0, 0)) is None
    assert derive_completion(borrowed, replace(tight, capacity=(3,)))((0, 0)) is not None

    late_claim = (0, 0, 2, 0)
    deferred = replace(borrowed, held=(late_claim, memory_profile))
    assert tuple(map(max, deferred.held)) == tuple(map(max, borrowed.held))
    assert derive_completion(deferred, tight)((0, 0)) is not None

    states_checked = 0
    configurations = 0
    for jobs in range(1, 4):
        profiles = (memory_profile,) * jobs
        dependencies = [()]
        if jobs >= 2:
            dependencies.append(borrowed.prerequisites)
        deferred_profiles = (late_claim, *profiles[1:])
        for holds, prerequisites, capacity in product(
            (profiles, deferred_profiles), dependencies, range(1, 6)
        ):
            for binding in {(0,) * jobs, tuple(range(jobs))}:
                domain = ResourceDomain(binding, (capacity,) * (max(binding) + 1))
                states_checked += compare(Program(holds, prerequisites), domain)
                configurations += 1
    print(f"Finite search agrees with complete orders at {states_checked} reachable states in {configurations} configurations.")
    print("All pairs of jobs can overlap, but admitting a third can eliminate every completion.")
    print("Changing a pool binding, capacity, or cross-job prerequisite changes which orders are safe.")
    print("Deferred acquisition can admit a completion without changing peak demand or prerequisites.")


if __name__ == "__main__":
    main()
