"""Check the fare layout against clients built and linked independently."""
import argparse
import ctypes
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run

from .check import FEEDS
from .check import check as check_source
from .check_indexed import commands, request
from .kernel import build
from .quote import call_quote, quote
from .source import prepare
from .wire import DEFAULT_SCHEMA, reordered_schema, row_struct, symbol


def link(source, headers, archive, output):
    return run(["clang++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror",
                "-I", headers, source, archive, "-lsqlite3", "-o", output],
               capture_output=True, text=True, timeout=30)


def check_inputs(catalogs, edition, expected, executable):
    _, legs, _ = FEEDS[edition]
    agreed = [item["fare"] for item in expected["feeds"][edition]["observed"]]
    wanted = "".join(f"fare\t{receipt['product']}\t{receipt['leg_group']}\t{receipt['cents']}\n"
                     for receipt in agreed)
    output = run(commands(executable, catalogs, edition), text=True, input="".join(map(request, legs)),
                 capture_output=True, env={"PATH": ""}, timeout=8)
    assert (output.returncode, output.stdout, output.stderr) == (0, wanted, ""), output
    return len(agreed)


def check(compiler, archives, catalogs, work):
    work.mkdir()
    versions = [
        ("original", DEFAULT_SCHEMA, False),
        ("reordered", reordered_schema(), True),
    ]
    source = Path(__file__).with_name("indexed_consumer.cpp")
    qualified = {}
    for label, schema, reorder in versions:
        directory = work / label
        directory.mkdir()
        static = build(compiler, directory / "static", static=True, reorder=reorder)
        shared = build(compiler, directory / "shared", reorder=reorder)
        assert static["symbol"] == shared["symbol"] == symbol(schema)
        assert static["spg_sha256"] == shared["spg_sha256"]
        executable = directory / "client"
        linked = link(source, directory / "static", directory / "static/fare.a", executable)
        assert linked.returncode == 0, linked
        library = directory / "shared" / shared["library"]
        source_results = check_source(library, archives, schema)
        indexed = sum(check_inputs(catalogs, edition, source_results, executable) for edition in FEEDS)
        qualified[label] = {"static": static, "shared": shared,
                            "client_sha256": sha256(executable.read_bytes()).hexdigest(),
                            "raw_sql_comparison": source_results["feeds"], "indexed_queries": indexed}
    original, reordered = (qualified[item] for item in ("original", "reordered"))
    assert original["raw_sql_comparison"] == reordered["raw_sql_comparison"]
    assert original["static"]["symbol"] != reordered["static"]["symbol"]
    assert all(row_struct(DEFAULT_SCHEMA, r).size == row_struct(reordered_schema(), r).size
               for r in DEFAULT_SCHEMA["records"])
    declarations = [(work / label / "static/fare.h").read_text().replace(symbol(schema), "QUOTE_FUNCTION")
                    for label, schema, _ in versions]
    assert declarations[0] == declarations[1]

    mixed = []
    for host, library in (("original", "reordered"), ("reordered", "original")):
        new = work / f"invalid-{host}"
        failure = link(source, work / host / "static", work / library / "static/fare.a", new)
        assert failure.returncode != 0 and qualified[host]["static"]["symbol"] in failure.stderr
        assert not new.exists()
        dynamic = work / library / "shared" / qualified[library]["shared"]["library"]
        schema = DEFAULT_SCHEMA if host == "original" else reordered_schema()
        try:
            quote(dynamic, None, schema)
        except ValueError as error:
            assert "expected fare wire declaration" in str(error)
        else:
            raise AssertionError("mixed versions reached the native call")
        mixed.append({"host": host, "library": library,
                      "link_failed_on_missing_export": True, "dynamic_lookup_refused": True})

    # These two opposing rules are both present in the original MBTA table.
    # The fixture checks the rule semantics without claiming a real itinerary across these areas.
    approval, (_, leg), _ = FEEDS["20261120"]
    fixed = prepare(archives / "20261120.zip", approval, leg)
    origin = "area_commuter_rail_zone_1a"
    destination = "area_fairmount_line_zone_1a"
    pair = {(r["from_area_id"], r["to_area_id"]): r for r in fixed.rules
            if r["fare_product_id"] == "prod_cr_zone_1a" and
            (r["from_area_id"], r["to_area_id"]) in {(origin,destination), (destination,origin)}}
    assert len(pair) == 2 and pair[origin,destination]["leg_group_id"] != pair[destination,origin]["leg_group_id"]
    inputs = replace(fixed, memberships={leg.origin: frozenset((origin,)), leg.destination: frozenset((destination,))},
                     rules=tuple(pair.values()))
    target = work / "reordered/shared" / reordered["shared"]["library"]
    compatible = quote(target, inputs, reordered_schema())
    forced_entry = getattr(ctypes.CDLL(str(target)), symbol(reordered_schema()))
    without_guard = call_quote(forced_entry, inputs, DEFAULT_SCHEMA)
    assert compatible["leg_group"] == pair[origin,destination]["leg_group_id"]
    assert without_guard["leg_group"] == pair[destination,origin]["leg_group_id"]
    assert without_guard["product"] == compatible["product"] and without_guard["cents"] == compatible["cents"] == 240
    return {
        "same_c_signature_and_record_widths": True, "mixed": mixed,
        "directional_rules": {"compatible": compatible, "without_identity_guard": without_guard},
        "wire_versions": {
            label: {key: result[key] for key in ("static", "shared", "client_sha256", "indexed_queries")}
            for label, result in qualified.items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("compiler", "archives", "catalogs", "work"):
        parser.add_argument(key, type=lambda name: Path(name).resolve())
    print(json.dumps(check(**vars(parser.parse_args())), indent=2))
