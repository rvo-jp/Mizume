"""Compare compound migrations that edit only affected node pages."""
from argparse import ArgumentParser
import ctypes
import hashlib
import json
from pathlib import Path
import statistics
from platform import machine, system
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.review.incoming_index import exchange
from benchmarks.native.native_format import library_name


def seed(binary, graph, count, unrelated, *, spread):
    e = GraphEdits()
    value = e.integer(17)
    param, = e.parameters(["request"])
    fee = e.function("fee", [param], e.binary("add", e.read(param), value))
    members, calls = [], []
    e.node("module", name="fees", functions=[fee], exports=[fee])
    for position in range(count + unrelated):
        active = ((position * count // (count + unrelated) == len(calls)) if spread
                  else position < count)
        if active and len(calls) < count:
            invocation = e.node("call", function=fee, args=[e.integer(len(calls) % 12)])
            result = e.binary("add", invocation, e.integer(len(calls)))
            caller = e.function(f"caller_{len(calls)}", [], result)
            members.append(caller)
            calls.append(invocation)
        else:
            e.function(f"irrelevant_{position}", [], e.integer(position))
    assert len(calls) == count
    module = e.node("module", name="routes", functions=members, exports=members)
    e.commit(binary, graph)
    request = dict(revision=1, edits=[dict(op="introduce_variant", function=fee, literal=value,
        name="value", variant="fee_at", caller_modules=[module], retain_delegation="Keep original fee")])
    return request, fee, members, calls


def native(binary, graph, response, fee, members):
    saved = json.loads(graph.read_bytes())
    e = GraphEdits(saved["revision"], saved["next_id"])
    variant = response["refactorings"][0]["variant"]
    for symbol, function, arity in (
        ("legacy", fee, 1), ("variant", variant, 2),
        ("first_case", members[0], 0), ("last_case", members[-1], 0)
    ):
        e.node("c_export", symbol=symbol, function=function, arity=arity)
    e.commit(binary, graph)
    path = library_name("fees")
    rpc, report = call(binary, graph, "build", dict(artifact="dylib", output=path))
    assert not rpc["isError"], report
    library = ctypes.CDLL(str(graph.parent / path))
    assert library.legacy(0) == library.first_case() == 17
    assert library.last_case() == len(members) - 1 + 17 + (len(members) - 1) % 12
    for value in (0, -11, 2147483647, -2147483648):
        assert library.variant(0, value) == value
    return hashlib.sha256((graph.parent / path).read_bytes()).hexdigest()


def measure(root, binaries, count, unrelated, repeats, *, spread):
    root.mkdir()
    base = root / "seed.spg.json"
    proposal, fee, members, calls = seed(binaries[0], base, count, unrelated, spread=spread)
    original = base.read_bytes()
    numbers = {}
    for mode in ("cold", "with_reference_query"):
        requests = [("apply", proposal)]
        if mode != "cold":
            requests.insert(0, ("nodes", dict(incoming_to=fee, incoming_kind="call", incoming_context=True)))
        trials, expected = [[], []], None
        for test in range(repeats):
            for arm in (test % 2, (test+1) % 2):
                folder = root / f"{mode}-{test}-{arm}"
                folder.mkdir()
                graph = folder / base.name
                graph.write_bytes(original)
                bodies, timing = exchange(binaries[arm], graph, requests)
                response = bodies[-1]
                assert response["refactorings"][0]["updated_calls"] == count
                assert response["verified_migration"]["migrated_calls"] == count
                after = graph.read_bytes()
                state = json.loads(after)
                variant = response["refactorings"][0]["variant"]
                assert all(state["nodes"][str(site)]["function"] == variant for site in calls)
                actual = (bodies, hashlib.sha256(after).hexdigest())
                expected = expected or actual
                assert expected == actual
                trials[arm].append(timing)
                if test == 0 and mode == "cold":
                    binary_sha = native(binaries[arm], graph, response, fee, members)
                    if arm:
                        assert binary_sha == prior_native
                    prior_native = binary_sha
        numbers[mode] = dict(outcome_sha256=expected[1], trials=trials,
                             median_ms=[statistics.median(t["wall_ns"] for t in ts)/1e6 for ts in trials],
                             median_rss=[statistics.median(t["max_rss_bytes"] for t in ts) for ts in trials])
    return numbers


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, nargs=2)
    parser.add_argument("--callers", type=int, default=200)
    parser.add_argument("--unrelated", type=int, default=20_000)
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--spread", action="store_true")
    args = parser.parse_args()
    arms = [binary.resolve() for binary in args.binaries]
    if min(args.callers, args.repetitions) < 1 or args.unrelated < 0:
        parser.error("provide positive caller and repetition counts and a nonnegative unrelated count")
    with TemporaryDirectory() as directory:
        rows = measure(Path(directory).resolve() / "trial", arms,
                       args.callers, args.unrelated, args.repetitions, spread=args.spread)
    print(json.dumps(dict(host=f"{system()} {machine()}",
                          binaries_sha256=[hashlib.sha256(binary.read_bytes()).hexdigest() for binary in arms],
                          callers=args.callers, unrelated=args.unrelated, repetitions=args.repetitions,
                          spread=args.spread, scenarios=rows), indent=2))
