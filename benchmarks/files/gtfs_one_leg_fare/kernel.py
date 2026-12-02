"""Construct the bounded rule and offer joins through the public Mizume API."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from struct import pack

from benchmarks.files.parquet_row_groups.compact import Edits
from benchmarks.files.pmtiles_graph_directory.directory import store_words
from benchmarks.native.native_format import library_name
from benchmarks.support import ROOT, call

ROW_BYTES = 16
MAX_ROWS = 256
MAX_AMOUNT_BYTES = 8192
MAX_PRICE_BYTES = 24
RESULT_BYTES = 24
BAD_DATA, NO_OFFER, AMBIGUOUS = 65, 67, 68
DECIMAL_FUNCTION, DECIMAL_RESULT, DECIMAL_PARSED, DECIMAL_INVALID, DECIMAL_OVERFLOW = range(3000, 3005)


def word(e, view, offset, displacement):
    position = e.binary("size_add", e.read(offset), e.size(displacement))
    return e.widen(e.node("view_u32_le", view=e.read(view), index=position, on_short=0))


def row_count(e, view):
    return e.binary("size_shift_right", e.length(e.read(view)), e.size(4))


def bounded(e, view):
    length = e.length(e.read(view))
    reconstructed = e.binary("size_multiply", row_count(e, view), e.size(ROW_BYTES))
    return e.both(e.size_at_most(length, e.size(MAX_ROWS * ROW_BYTES)),
                  e.binary("size_equal", e.length(e.read(view)), reconstructed))


def groups(e, data, fields, prefix):
    index = e.parameter(f"{prefix}_index", "size")
    offset = e.local(f"{prefix}_offset", "size", e.binary("size_multiply", e.read(index), e.size(ROW_BYTES)))
    values = [e.local(key, "size", word(e, data, offset, n * 4)) for n, key in enumerate(fields)]
    return index, offset, values


def price_lookup(e):
    r, z, b, n = e.read, e.size, e.binary, e.node
    products, amounts = (e.parameter(name, "byte_view") for name in ("products", "amounts"))
    product, media = (e.parameter(name, "size") for name in ("product", "media"))
    result_type, result_fields = e.record("FarePrice", status="i32", cents="size")
    status = e.local("status", "i32", e.integer(NO_OFFER))
    cents = e.local("cents", "size", z(0))
    index, offset, columns = groups(e, products, ("offer_product", "offer_media", "amount_start", "amount_length"), "offer")
    offer_product, offer_media, start, length = columns
    selected = e.both(b("size_equal", r(offer_product), r(product)), b("size_equal", r(offer_media), r(media)))
    end = e.local("amount_end", "size", b("size_add", r(start), r(length)))
    data = n("view_slice", view=r(amounts), start=r(start), end=r(end))
    price = e.local("price", {"sum": DECIMAL_RESULT}, e.call(DECIMAL_FUNCTION, data, z(2)))
    payload = e.parameter("decimal_cents", "size")
    ok = e.value(result_type, result_fields, status=e.integer(0), cents=r(payload))
    def error():
        return e.value(result_type, result_fields, status=e.integer(BAD_DATA), cents=z(0))

    match = n("match_sum", sum=DECIMAL_RESULT, value=r(price), returns={"record": result_type}, arms=[
        {"variant": DECIMAL_PARSED, "binding": payload, "result": ok},
        {"variant": DECIMAL_INVALID, "result": error()},
        {"variant": DECIMAL_OVERFLOW, "result": error()},
    ])
    checked = e.local("checked_price", {"record": result_type}, match)
    parse_price = [price, checked, e.put(status, e.get(r(checked), result_fields["status"])),
                   e.put(cents, e.get(r(checked), result_fields["cents"]))]
    good = e.both(b("equal", r(status), e.integer(NO_OFFER)),
                  e.size_at_most(r(end), e.length(r(amounts))), e.size_at_most(r(length), z(MAX_PRICE_BYTES)))
    visit = e.when(selected, [end, e.when(good, parse_price, [e.put(status, e.integer(BAD_DATA))])])
    loop = n("for_range", index=index, start=z(0), end=row_count(e, products),
             body=e.block(offset, *columns, visit))
    result = e.value(result_type, result_fields, status=r(status), cents=r(cents))
    return e.function("lookup_fare_price", [products, amounts, product, media],
                      {"record": result_type}, [status, cents, loop], result), result_type, result_fields


def rule_quote(e):
    r, z, b, n = e.read, e.size, e.binary, e.node
    lookup, price_type, price_fields = price_lookup(e)
    rules, products, amounts = [e.parameter(name, "byte_view") for name in ("rules", "products", "amounts")]
    origin, destination, media = [e.parameter(name, "size") for name in ("origin_areas", "destination_areas", "media")]
    output = e.parameter("fare", "byte_output")
    status = e.local("result", "i32", e.integer(NO_OFFER))
    chosen_product, chosen_group, cents = [e.local(name, "size", z(0))
                                           for name in ("selected_product", "selected_group", "selected_cents")]
    index, offset, columns = groups(e, rules, ("from_area", "to_area", "fare_product", "leg_group"), "rule")
    source, target, product, group = columns

    def area_matches(mask, identifier):
        specified = b("size_less_than", z(0), r(identifier))
        bit = e.narrow(b("size_shift_right", r(mask), r(identifier)))
        return n("if_value", condition=specified, when_true=b("equal", b("bit_and", bit, e.integer(1)), e.integer(1)),
                 when_false=b("size_equal", r(mask), z(0)), returns="bool")

    # Identifier 0 is the single flat-rule marker. Nonzero identifiers are area-set bit positions.
    complete_pair = n("if_value", condition=b("size_equal", r(source), z(0)), returns="bool",
                      when_true=b("size_equal", r(target), z(0)), when_false=b("size_less_than", z(0), r(target)))
    well_formed = e.both(e.size_at_most(r(source), z(63)), e.size_at_most(r(target), z(63)), complete_pair,
                         b("size_less_than", z(0), r(product)), b("size_less_than", z(0), r(group)))
    applicable = e.both(area_matches(origin, source), area_matches(destination, target))
    price = e.local("offer_price", {"record": price_type}, e.call(lookup, r(products), r(amounts), r(product), r(media)))
    priced = e.local("price_status", "i32", e.get(r(price), price_fields["status"]))
    same_offer = e.both(b("size_equal", r(chosen_product), r(product)),
                        b("size_equal", r(chosen_group), r(group)))
    candidate = e.when(b("equal", r(status), e.integer(NO_OFFER)), [
        e.put(chosen_product, r(product)), e.put(chosen_group, r(group)),
        e.put(cents, e.get(r(price), price_fields["cents"])), e.put(status, e.integer(0)),
    ], [e.when(e.negate(same_offer), [e.put(status, e.integer(AMBIGUOUS))])])
    match = e.when(applicable, [price, priced, *e.choose([
        (b("equal", r(priced), e.integer(BAD_DATA)), [e.put(status, e.integer(BAD_DATA))]),
        (b("equal", r(priced), e.integer(0)), [candidate]),
    ])])
    active = e.negate(b("equal", r(status), e.integer(BAD_DATA)))
    visit = e.when(active, [e.when(well_formed, [match], [e.put(status, e.integer(BAD_DATA))])])
    loop = n("for_range", index=index, start=z(0), end=row_count(e, rules),
             body=e.block(offset, *columns, visit))
    emit = e.when(b("equal", r(status), e.integer(0)), store_words(e, output, (chosen_product, chosen_group, cents)))
    ready = e.both(bounded(e, rules), bounded(e, products), e.size_at_most(e.length(r(amounts)), z(MAX_AMOUNT_BYTES)),
                   b("size_less_than", z(0), r(media)), b("size_equal", e.length(r(output)), z(RESULT_BYTES)))
    checked = e.when(ready, [loop, emit], [e.put(status, e.integer(BAD_DATA))])
    entry = e.function("select_cash_fare", [rules, products, amounts, origin, destination, media, output],
                       "i32", [status, chosen_product, chosen_group, cents, checked], r(status))
    return entry, lookup


def component():
    edits = Edits()
    entry, lookup = rule_quote(edits)
    edits.node("module", name="fare_rules", functions=[entry, lookup], exports=[entry])
    exported = edits.node("c_export", symbol="quote_fare", function=entry, signature={
        "params": ["const_u8_bytes"] * 3 + ["size"] * 3 + ["mutable_u8_bytes"], "returns": "i32",
    })
    # Supply fixtures at the same ABI boundary as the native caller.
    original_rules = pack("<4I", 1, 2, 11, 3)
    original_offers = pack("<4I", 11, 1, 0, 5)
    original_amount = b"12.25"
    old = b"\x94" * RESULT_BYTES

    def required(statement, status, *, rules=original_rules, offers=original_offers,
                 amount=original_amount, origin=2, destination=4, media=1, result=old):
        args = [list(value) for value in (rules, offers, amount)]
        args += [{"size": value} for value in (origin, destination, media)]
        args.append({"output": {"initial": list(old), "expected": list(result)}})
        edits.node("requirement", statement=statement, targets=[exported], inputs=args,
                   expected_result=status, retained=True)

    exact = pack("<3Q", 11, 3, 1225)
    required("Select an exact area pair and decimal amount", 0, result=exact)
    required("Preserve a matching area when the stop belongs to other areas", 0, origin=34, result=exact)
    required("Use the one flat rule for unclassified stops", 0, origin=0, destination=0,
             rules=pack("<4I", 0, 0, 11, 3), result=exact)
    required("An incompatible medium does not authorize a quote", NO_OFFER, media=2)
    required("Find no offer for the reverse pair without rewriting the buffer", NO_OFFER, origin=4, destination=2)
    required("Reject a late malformed rule without retaining the first match", BAD_DATA,
             rules=original_rules + pack("<4I", 63, 64, 11, 3))
    required("Reject distinct matching groups even for the same price", AMBIGUOUS,
             rules=original_rules + pack("<4I", 1, 2, 11, 4))
    required("Do not round a price with finer granularity", BAD_DATA, amount=b"1.005")
    required("Duplicate offers are invalid", BAD_DATA, offers=original_offers * 2)
    required("Reject a truncated final rule", BAD_DATA, rules=original_rules[:-1])

    application = json.loads((ROOT / "apps/gtfs-fare-check/fare.component.json").read_bytes())
    decimal, = (module for module in application["dependencies"] if module["module"] == "fixed_decimal")
    return edits.component(dependencies=[decimal])


def build(compiler, work, *, static=False):
    work.mkdir()
    copyfile(ROOT / "stdlib/numeric.spg.json", work / "numeric.spg.json")
    (work / "fare.component.json").write_text(json.dumps(component(), separators=(",", ":")) + "\n")
    graph = work / "fare.spg.json"
    library = work / ("fare.a" if static else library_name("fare"))
    reply, receipt = call(compiler, graph, "deliver", {
        "revision": 0, "edits": [{"op": "assemble_component", "component": "fare.component.json"}],
        "artifact": "static_archive" if static else "dylib", "output": library.name,
    })
    assert not reply["isError"] and len(receipt["verified_requirements"]) == 10, receipt
    assert sha256(library.read_bytes()).hexdigest() == receipt["artifact"]["sha256"]
    result = {"compiler_sha256": sha256(compiler.read_bytes()).hexdigest(), "library": library.name,
              "library_sha256": receipt["artifact"]["sha256"], "spg_sha256": sha256(graph.read_bytes()).hexdigest(),
              "verified": len(receipt["verified_requirements"])}
    if static:
        reply, overview = call(compiler, graph, "overview", {"include_snapshot_sha256": True})
        assert not reply["isError"], overview
        snapshot = {key: overview[key] for key in ("revision", "snapshot_sha256")}
        reply, header = call(compiler, graph, "build", snapshot | {"artifact": "c_header", "output": "fare.h"})
        assert not reply["isError"] and header["revision"] == receipt["revision"], header
        result["header_sha256"] = sha256((work / "fare.h").read_bytes()).hexdigest()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("compiler", "work"):
        parser.add_argument(key, type=lambda name: Path(name).resolve())
    parser.add_argument("--static", action="store_true")
    print(json.dumps(build(**vars(parser.parse_args())), indent=2))
