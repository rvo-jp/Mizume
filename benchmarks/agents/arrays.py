"""A local edit in a multi-module application with a runtime array workload."""

import json

from benchmarks.agents.workloads import Case

TASK = "array"
HANDOFF_TASK = "array-handoff"
SLOTS = 16
MAX_EVENTS = 2_000_001
BOOSTED = (3, 10)
PROMPT = (
    "In the existing application, change only weights::increment(slot: i32) -> i32. "
    "It must return 2 for slots 3 and 10 and 1 otherwise. Preserve the module interfaces "
    "and keep application::compute(events: i32) unchanged. It maintains 16 counters, "
    "updates them in round-robin order for the requested number of events (clamped from "
    "0 through 2,000,001), and returns the sum of each count times its 1-based slot number."
)
REPAIR_PROMPT = (
    "Repair a regression in the existing array application. With 5 events, "
    "application::compute currently returns 13 but should return 19. The application maintains "
    "16 counters, updates them in round-robin order for the requested number of events "
    "(clamped from 0 through 2,000,001), and sums each count times its 1-based slot number. "
    "weights::increment returns 2 for slots 3 and 10 and 1 otherwise. "
    "Change only application::compute; preserve the weights module and public interfaces."
)


def cases(changed, *, slot_bias=1):
    def increment(slot):
        return 2 if changed and slot in BOOSTED else 1

    results = [
        Case("weights::increment", (slot,), increment(slot), regression=slot not in BOOSTED)
        for slot in (-1, 0, *BOOSTED, SLOTS - 1)
    ]
    for events in (-2**31, -1, 0, 5, 11, 17, 37, MAX_EVENTS, 2**31 - 1):
        cycles, remainder = divmod(max(0, min(events, MAX_EVENTS)), SLOTS)
        weighted = sum(
            (index + slot_bias) * (cycles + (index < remainder)) * increment(index)
            for index in range(SLOTS)
        )
        results.append(Case(
            "application::compute", (events,), weighted,
            timed=events == MAX_EVENTS, regression=events <= 3,
        ))
    return results


def local_edit(arm, before, after, *, repair=False):
    """Check that the existing modules outside the current task's scope were preserved."""
    if arm != "mizume":
        weights = b"pub mod weights {" if arm == "rust" else b"namespace weights {"
        application = b"pub mod application {" if arm == "rust" else b"namespace application {"
        if repair:
            old_prefix, _, _ = before.partition(application)
            new_prefix, marker, _ = after.partition(application)
            return bool(marker and old_prefix == new_prefix)
        old_prefix, _, old_rest = before.partition(weights)
        new_prefix, marker, new_rest = after.partition(weights)
        _, _, old_application = old_rest.partition(application)
        _, after_marker, new_application = new_rest.partition(application)
        return bool(marker and after_marker and old_prefix == new_prefix
                    and old_application == new_application)

    original = json.loads(before)
    updated = json.loads(after)
    if original["entry"] != updated["entry"]:
        return False
    old, new = original["nodes"], updated["nodes"]
    module_name = "application" if repair else "weights"
    module, = (node for node in old.values() if node["kind"] == "module" and node["name"] == module_name)
    member, = module["functions"]
    function = str(member)
    if repair:
        # The fixture allocates the compute function's contents between its parameter
        # and its root. The first edit preserves that entire interval.
        parameter, = old[function]["params"]
        mutable = {str(identifier) for identifier in range(parameter + 1, member + 1)}
    else:
        mutable = {function, str(old[function]["body"]), str(old[function]["result"])}
    allowed_added_kinds = {"block", "let", "set", "if", "i32", "bool", "read", "binary", "call",
                           "array", "array_len", "load_element", "store_element"}
    if any(old[identifier] != new.get(identifier) for identifier in old.keys() - mutable):
        return False
    if any(new[identifier]["kind"] not in allowed_added_kinds for identifier in new.keys() - old.keys()):
        return False
    return all(new.get(function, {}).get(key) == old[function][key]
               for key in ("kind", "name", "params", "returns"))


def seed(changed=False, *, slot_bias=1):
    requests = [{"op": "begin", "revision": 0}]

    def node(kind, **fields):
        identifier = len(requests)
        requests.append({"op": "insert", "node": {"kind": kind, **fields}})
        return identifier

    def number(value):
        return node("i32", value=value)

    def read(binding):
        return node("read", binding=binding)

    def block(*statements):
        return node("block", statements=statements)

    def local(name, value):
        return node("let", name=name, ty="i32", value=value)

    def set_value(binding, value):
        return node("set", binding=binding, value=value)

    def binary(op, left, right):
        return node("binary", op=op, left=left, right=right)

    def if_true(condition, *statements):
        return node("if", condition=condition, then_block=block(*statements), else_block=block())

    def increment_local(binding):
        return set_value(binding, binary("add", read(binding), number(1)))

    def function(name, parameter, body, result):
        return node("function", name=name, params=[parameter], body=body, returns="i32", result=result)

    slot = node("parameter", name="slot", ty="i32")
    increment_body = block()
    default_weight = number(1)
    increment = function("increment", slot, increment_body, default_weight)

    events = node("parameter", name="events", ty="i32")
    limit = local("limit", read(events))
    clamp = if_true(binary("less_than", number(MAX_EVENTS), read(limit)), set_value(limit, number(MAX_EVENTS)))
    counters = node("array", name="counters", ty="i32", elements=[number(0) for _ in range(SLOTS)])
    cursor = local("cursor", number(0))
    processed = local("processed", number(0))
    current = node("load_element", array=counters, index=read(cursor))
    bump = node("call", function=increment, args=[read(cursor)])
    update = node("store_element", array=counters, index=read(cursor), value=binary("add", current, bump))
    next_slot = increment_local(cursor)
    length = node("array_len", array=counters)
    wrap_slot = if_true(binary("equal", read(cursor), length), set_value(cursor, number(0)))
    event_loop = node(
        "while", condition=binary("less_than", read(processed), read(limit)),
        body=block(update, next_slot, wrap_slot, increment_local(processed)),
    )
    total = local("total", number(0))
    reset_slot = set_value(cursor, number(0))
    count = node("load_element", array=counters, index=read(cursor))
    slot_weight = binary("add", read(cursor), number(slot_bias))
    contribution = binary("multiply", count, slot_weight)
    accumulate = set_value(total, binary("add", read(total), contribution))
    total_loop = node(
        "while", condition=binary("less_than", read(cursor), node("array_len", array=counters)),
        body=block(accumulate, increment_local(cursor)),
    )
    compute = function(
        "compute", events,
        block(limit, clamp, counters, cursor, processed, event_loop, total, reset_slot, total_loop),
        read(total),
    )
    node("module", name="weights", functions=[increment], exports=[increment])
    node("module", name="application", functions=[compute], exports=[compute])
    if changed:
        weight = local("weight", default_weight)
        branches = [
            if_true(binary("equal", read(slot), number(index)), set_value(weight, number(2)))
            for index in BOOSTED
        ]
        result = read(weight)
        requests += [
            {"op": "replace", "id": increment_body,
             "node": {"kind": "block", "statements": [weight, *branches]}},
            {"op": "replace", "id": increment,
             "node": {"kind": "function", "name": "increment", "params": [slot],
                      "body": increment_body, "returns": "i32", "result": result}},
        ]
    requests.append({"op": "commit"})

    rust_weight = "if slot == 3 || slot == 10 { 2 } else { 1 }" if changed else "1"
    cpp_weight = "slot == 3 || slot == 10 ? 2 : 1" if changed else "1"
    rust = f"""pub mod weights {{
    pub fn increment(slot: i32) -> i32 {{ {rust_weight} }}
}}
pub mod application {{
    pub fn compute(events: i32) -> i32 {{
        let mut counters = [0; {SLOTS}];
        let mut slot = 0;
        for _ in 0..events.clamp(0, {MAX_EVENTS}) {{
            counters[slot] += super::weights::increment(slot as i32);
            slot += 1;
            if slot == counters.len() {{ slot = 0; }}
        }}
        counters.iter().enumerate().map(|(i, count)| (i as i32 + {slot_bias}) * count).sum()
    }}
}}
"""
    cpp = f"""#include <algorithm>
#include <array>
#include <cstdint>
namespace weights {{
    std::int32_t increment(std::int32_t slot) {{ return {cpp_weight}; }}
}}
namespace application {{
    std::int32_t compute(std::int32_t events) {{
        std::array<std::int32_t, {SLOTS}> counters{{}};
        std::size_t slot = 0;
        for (std::int32_t i = 0; i < std::clamp(events, std::int32_t(0), std::int32_t({MAX_EVENTS})); ++i) {{
            counters[slot] += weights::increment(static_cast<std::int32_t>(slot));
            ++slot;
            if (slot == counters.size()) slot = 0;
        }}
        std::int32_t total = 0;
        for (std::size_t i = 0; i < counters.size(); ++i)
            total += (static_cast<std::int32_t>(i) + {slot_bias}) * counters[i];
        return total;
    }}
}}
"""
    return {"rust": rust, "cpp": cpp}, requests
