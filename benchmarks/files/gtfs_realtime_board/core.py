"""Build the departure decision and its C boundary with structural edits."""
import argparse
import ctypes
from enum import IntEnum
from pathlib import Path

from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call


class Trip(IntEnum):
    ABSENT = 0
    SCHEDULED = 1
    CANCELED = 2


class Stop(IntEnum):
    ABSENT = 0
    SCHEDULED = 1
    SKIPPED = 2
    NO_DATA = 3
    REASSIGNED = 4


class Event(IntEnum):
    ABSENT = 0
    TIME = 1
    DELAY = 2


class State(IntEnum):
    INVALID = 0
    NO_TRIP_UPDATE = 1
    NO_STOP_UPDATE = 2
    CANCELED = 3
    SKIPPED = 4
    NO_DATA = 5
    REASSIGNED = 6
    NO_DEPARTURE = 7
    ESTIMATED = 8


SIGNATURE = ("i32", "i32", "i32", "size", "size", "i32")
PARAMETERS = ("trip", "stop", "event", "scheduled", "absolute", "delay")
LIBRARY = library_name("libgtfs_departure")


def expect(binary, graph, tool, arguments):
    reply, result = call(binary, graph, tool, arguments)
    if reply["isError"]:
        raise ValueError(result)
    return result


def build(binary, directory):
    graph = directory / "departure.spg.json"
    edits = GraphEdits()
    node = edits.node

    def parameters():
        return [
            node("parameter", name=name, ty=ty)
            for name, ty in zip(PARAMETERS, SIGNATURE, strict=True)
        ]

    variants = {
        state: node("sum_variant", name=state.name.lower(),
                    **({"payload": "size"} if state == State.ESTIMATED else {}))
        for state in State
    }
    forecast = node("sum_type", name="DepartureForecast", variants=list(variants.values()))
    forecast_type = {"sum": forecast}

    def outcome(state, **payload):
        return node("sum_value", sum=forecast, variant=variants[state], **payload)

    def test(parameter, value):
        return edits.binary("equal", edits.read(parameter), edits.integer(value))

    def choose(condition, when_true, when_false, returns=forecast_type):
        return node("if_value", condition=condition, when_true=when_true,
                    when_false=when_false, returns=returns)

    def number(value):
        return node("size", value=str(value) if value > (1 << 53) - 1 else value)

    scheduled = node("parameter", name="scheduled", ty="size")
    delay = node("parameter", name="delay", ty="i32")
    negative = edits.binary("less_than", edits.read(delay), edits.integer(0))
    magnitude = node(
        "size_from_u32",
        value=choose(negative, edits.binary("subtract", edits.integer(0), edits.read(delay)),
                     edits.read(delay), "i32"),
    )
    magnitude_binding = node("let", name="delay_magnitude", ty="size", value=magnitude)
    insufficient = edits.binary("size_less_than", edits.read(scheduled), edits.read(magnitude_binding))
    excess = edits.binary(
        "size_less_than",
        edits.binary("size_subtract", number((1 << 64) - 1), edits.read(magnitude_binding)),
        edits.read(scheduled),
    )
    subtract = edits.binary("size_subtract", edits.read(scheduled), edits.read(magnitude_binding))
    add = edits.binary("size_add", edits.read(scheduled), edits.read(magnitude_binding))
    adjusted = choose(edits.binary("less_than", edits.read(delay), edits.integer(0)),
                      choose(insufficient, number(0), subtract, "size"),
                      choose(excess, number(0), add, "size"), "size")
    adjusted_binding = node("let", name="adjusted_departure", ty="size", value=adjusted)
    adjusted_result = choose(
        edits.binary("size_less_than", number(0), edits.read(adjusted_binding)),
        outcome(State.ESTIMATED, payload=edits.read(adjusted_binding)), outcome(State.INVALID),
    )
    delay_block = node("block", statements=[magnitude_binding, adjusted_binding])
    adjust = node("function", name="apply_delay", params=[scheduled, delay],
                  body=delay_block, returns=forecast_type, result=adjusted_result)

    # Parameters have a single owner. The main entry forwards to the delay helper.
    params = parameters()
    trip, stop, event, scheduled, absolute, delay = params
    body = node("block", statements=[])
    positive = edits.binary("size_less_than", number(0), edits.read(absolute))
    absolute_prediction = choose(positive, outcome(State.ESTIMATED, payload=edits.read(absolute)),
                                 outcome(State.INVALID))
    delay_prediction = node("call", function=adjust, args=[edits.read(scheduled), edits.read(delay)])
    result = outcome(State.INVALID)
    for observed, value in reversed([
        (Event.ABSENT, outcome(State.NO_DEPARTURE)),
        (Event.TIME, absolute_prediction),
        (Event.DELAY, delay_prediction),
    ]):
        result = choose(test(event, observed), value, result)
    result = choose(test(stop, Stop.SCHEDULED), result, outcome(State.INVALID))
    for observed, value in [
        (Stop.REASSIGNED, State.REASSIGNED), (Stop.NO_DATA, State.NO_DATA),
        (Stop.SKIPPED, State.SKIPPED), (Stop.ABSENT, State.NO_STOP_UPDATE),
    ]:
        result = choose(test(stop, observed), outcome(value), result)
    result = choose(test(trip, Trip.SCHEDULED), result, outcome(State.INVALID))
    result = choose(test(trip, Trip.ABSENT), outcome(State.NO_TRIP_UPDATE), result)
    result = choose(test(trip, Trip.CANCELED), outcome(State.CANCELED), result)
    decide = node("function", name="decide", params=params, body=body,
                  returns=forecast_type, result=result)

    def export(name, returns, expose_time):
        arguments = parameters()
        observed = node("call", function=decide, args=[edits.read(param) for param in arguments])
        arms = []
        for state, variant in variants.items():
            arm = {"variant": variant}
            if state == State.ESTIMATED and expose_time:
                arm["binding"] = node("parameter", name="time", ty="size")
                arm["result"] = edits.read(arm["binding"])
            elif expose_time:
                arm["result"] = number(0)
            else:
                arm["result"] = edits.integer(state)
            arms.append(arm)
        result = node("match_sum", sum=forecast, value=observed, returns=returns, arms=arms)
        fn = node("function", name=name, params=arguments, returns=returns, result=result,
                  body=node("block", statements=[]))
        boundary = node("c_export", symbol=name, function=fn,
                        signature={"params": list(SIGNATURE), "returns": returns})
        return fn, boundary

    state_fn, state_abi = export("departure_state", "i32", False)
    epoch_fn, epoch_abi = export("departure_epoch", "size", True)
    node("module", name="departure",
         functions=[adjust, decide, state_fn, epoch_fn], exports=[decide, state_fn, epoch_fn])

    def retained(trip, stop, event, scheduled, absolute, delay, state, predicted=None):
        expected = {"sum": forecast, "variant": variants[state]}
        if predicted is not None:
            expected["payload"] = {"size": predicted}
        node("requirement", statement=f"Classify boarding departure as {state.name.lower()}",
             targets=[decide], retained=True, expected_result=expected,
             inputs=[trip, stop, event, {"size": scheduled}, {"size": absolute}, delay])

    retained(Trip.CANCELED, Stop.SCHEDULED, Event.TIME, 100, 200, 0, State.CANCELED)
    retained(Trip.SCHEDULED, Stop.SKIPPED, Event.TIME, 100, 200, 0, State.SKIPPED)
    retained(Trip.SCHEDULED, Stop.NO_DATA, Event.TIME, 100, 200, 0, State.NO_DATA)
    retained(Trip.SCHEDULED, Stop.REASSIGNED, Event.TIME, 100, 200, 0, State.REASSIGNED)
    retained(Trip.ABSENT, Stop.ABSENT, Event.ABSENT, 100, 0, 0, State.NO_TRIP_UPDATE)
    retained(Trip.SCHEDULED, Stop.ABSENT, Event.ABSENT, 100, 0, 0, State.NO_STOP_UPDATE)
    retained(Trip.SCHEDULED, Stop.SCHEDULED, Event.ABSENT, 100, 0, 0, State.NO_DEPARTURE)
    retained(Trip.SCHEDULED, Stop.SCHEDULED, Event.TIME, 100, 200, 0, State.ESTIMATED, 200)
    retained(Trip.SCHEDULED, Stop.SCHEDULED, Event.DELAY, 100, 0, 0, State.ESTIMATED, 100)
    retained(Trip.SCHEDULED, Stop.SCHEDULED, Event.DELAY, 100, 0, -25, State.ESTIMATED, 75)
    retained(Trip.SCHEDULED, Stop.SCHEDULED, Event.DELAY, 1, 0, -2, State.INVALID)
    retained(Trip.SCHEDULED, Stop.SCHEDULED, Event.DELAY, str((1 << 64) - 1), 0, 1, State.INVALID)
    retained(Trip.SCHEDULED, Stop.SCHEDULED, Event.TIME, 100, str((1 << 64) - 1), 0,
             State.ESTIMATED, str((1 << 64) - 1))
    retained(Trip.SCHEDULED, Stop.SCHEDULED, Event.DELAY, 3_000_000_000, 0, -(1 << 31),
             State.ESTIMATED, 852_516_352)
    canceled = [Trip.CANCELED, Stop.SCHEDULED, Event.TIME, {"size": 100}, {"size": 200}, 0]
    confirmed = [Trip.SCHEDULED, Stop.SCHEDULED, Event.DELAY, {"size": 100}, {"size": 0}, 0]
    for case, state, epoch in ((canceled, State.CANCELED, 0), (confirmed, State.ESTIMATED, 100)):
        node("requirement", statement="The C consumer receives the same status", targets=[state_abi],
             retained=True, expected_result=state, inputs=case)
        node("requirement", statement="The C consumer receives only the selected time", targets=[epoch_abi],
             retained=True, expected_result={"size": epoch}, inputs=case)
    return expect(binary, graph, "deliver", {"revision": 0, "edits": edits.requests[1:],
                                              "artifact": "dylib", "output": LIBRARY, "receipt": "summary"})


def load(library):
    module = ctypes.CDLL(str(library))
    arity = (ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
             ctypes.c_size_t, ctypes.c_size_t, ctypes.c_int32)
    module.departure_state.argtypes = arity
    module.departure_state.restype = ctypes.c_int32
    module.departure_epoch.argtypes = arity
    module.departure_epoch.restype = ctypes.c_size_t

    def decide(*fact):
        state = State(module.departure_state(*fact))
        value = module.departure_epoch(*fact)
        if state == State.INVALID or (state == State.ESTIMATED) != (value > 0):
            raise ValueError("invalid typed departure fact")
        return state.name.lower(), value if state == State.ESTIMATED else None

    return decide


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda value: Path(value).resolve())
    parser.add_argument("directory", type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    args.directory.mkdir()
    receipt = build(args.compiler, args.directory)
    print(receipt["verified_requirements_count"])
