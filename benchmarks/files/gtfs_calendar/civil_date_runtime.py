"""Compare Gregorian ordinals from the public date module and C++ chrono."""

from argparse import ArgumentParser
import csv
from datetime import date
from io import TextIOWrapper
import json
from pathlib import Path
from shutil import copyfile
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.support import GraphEdits, ROOT, call, submit

from .mbta_import import digest, verified_archive


def prepare(binary, directory):
    source = directory / "numeric.spg.json"
    copyfile(ROOT / "stdlib" / source.name, source)
    result, pin = call(binary, source, "overview", {"view": "module_pin", "module": "civil_dates"})
    if result["isError"]:
        raise ValueError(pin)
    graph = directory / "dates.spg.json"
    result, imported = call(binary, graph, "apply", {"revision": 0, "edits": [
        {"op": "import_module", "module": "civil_dates",
         "snapshot": source.name, "scope": "module", "sha256": pin["sha256"]},
    ]})
    if result["isError"]:
        raise ValueError(imported)
    snapshot, = submit(binary, graph, [{"op": "inspect"}])

    def declared(kind, name):
        return next(int(identifier) for identifier, node in snapshot["nodes"].items()
                    if node["kind"] == kind and node.get("name") == name)

    parse = declared("function", "parse_yyyymmdd")
    ordinal = declared("function", "ordinal")
    weekday = declared("function", "weekday_monday_zero")
    day = declared("record_type", "civil_day")
    result_type = declared("sum_type", "civil_day_result")
    valid = declared("sum_variant", "calendar_day")
    invalid = declared("sum_variant", "invalid_day")
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    node = edits.node

    ordinal_field = node("record_field", name="ordinal", ty="size")
    weekday_field = node("record_field", name="weekday", ty="size")
    summary = node("record_type", name="civil_date_summary", fields=[ordinal_field, weekday_field])
    summary_type = {"record": summary}

    def record(ordinal_value, weekday_value):
        return node("record_value", record=summary, fields=[
            {"field": ordinal_field, "value": ordinal_value}, {"field": weekday_field, "value": weekday_value},
        ])

    data = node("parameter", name="readonly_input", ty="byte_view")
    parsed = node("parameter", name="checked_day", ty={"record": day})
    result = node("match_sum", sum=result_type, value=node("call", function=parse, args=[edits.read(data)]),
                  returns=summary_type, arms=[
        {"variant": valid, "binding": parsed, "result": record(
            node("call", function=ordinal, args=[edits.read(parsed)]),
            node("call", function=weekday, args=[edits.read(parsed)]),
        )},
        {"variant": invalid, "result": record(node("size", value=0), node("size", value=7))},
    ])
    describe = node("function", name="describe_day", params=[data], returns=summary_type,
                    result=result, body=node("block", statements=[]))
    data = node("parameter", name="readonly_input", ty="byte_view")
    result = node("call", function=describe, args=[edits.read(data)])
    export = node("function", name="civil_day_ordinal", params=[data], returns="size",
                  result=node("record_get", value=result, field=ordinal_field),
                  body=node("block", statements=[]))
    node("module", name="date_reader", functions=[describe, export], exports=[describe, export])
    node("c_export", symbol="civil_day_ordinal", function=export,
         signature={"params": ["const_bytes"], "returns": "size"})
    cases = ("00010101", "99991231", "15821015", "19000229", "20000229",
             "20240229", "21000229", "24000229", "20240031", "20241301", "20240200", "2024023", "２0240201")
    for value in cases:
        try:
            day_value = date.fromisoformat(value)
            wanted = day_value.toordinal(), day_value.weekday()
        except ValueError:
            wanted = 0, 7
        node("requirement", statement="Derive the independent ordinal and weekday from the public date type",
             targets=[describe], retained=True, inputs=[list(value.encode())],
             expected_result={"record": summary, "fields": {
                 str(ordinal_field): {"size": wanted[0]}, str(weekday_field): {"size": wanted[1]},
             }})
    edits.commit(binary, graph)
    reply, checked = call(binary, graph, "verify", {"strict": True, "summary": True})
    if reply["isError"] or checked["native_checks"] != len(cases):
        raise ValueError(checked)
    for artifact, output in (("object", "ordinal.o"), ("c_header", "imports.h")):
        reply, result = call(binary, graph, "build", {"artifact": artifact, "output": output})
        if reply["isError"]:
            raise ValueError(result)
    return checked["native_checks"]


def archive_dates(archives):
    for name, sha256 in archives:
        with verified_archive(Path(name), sha256) as feed:
            for file, keys in (("calendar.txt", ("start_date", "end_date")),
                               ("calendar_dates.txt", ("date",))):
                with TextIOWrapper(feed.open(file), encoding="utf-8-sig", newline="") as stream:
                    for row in csv.DictReader(stream, strict=True):
                        yield from (row[key] for key in keys)


def compare(binary, archives, loops, directory):
    examples = prepare(binary, directory)
    scope = Path(__file__).resolve().parent
    source = directory / "dates.txt"
    dates = list(archive_dates(archives))
    if not dates:
        raise ValueError("expected calendar dates")
    source.write_text("".join(value + "\n" for value in dates), encoding="ascii")
    expected = [date.fromisoformat(value).toordinal() for value in dates]
    commands = (
        ["clang", "-O3", "-std=c17", "-D_POSIX_C_SOURCE=200809L", "-I", directory, "-c",
         scope / "civil_date_driver.c", "-o", "driver.o"],
        ["clang", "-O3", "driver.o", "ordinal.o", "-o", "mizume"],
        ["clang++", "-O3", "-std=c++20", "-I", directory, "driver.o",
         scope / "civil_date_control.cpp", "-o", "cpp"],
    )
    for command in commands:
        run(command, cwd=directory, check=True, timeout=30)

    def execute(name, trials):
        return run([directory / name, source, str(trials)], cwd=directory,
                   check=True, capture_output=True, text=True, timeout=30).stdout.split()

    timing = {"mizume": [], "cpp": []}
    for name in timing:
        if list(map(int, execute(name, 1))) != expected:
            raise ValueError(f"{name} differed from the calendar source")
    for index in range(5):
        for name in (("mizume", "cpp") if index % 2 == 0 else ("cpp", "mizume")):
            checksum, elapsed = execute(name, loops)
            if int(checksum) != sum(expected) * loops:
                raise ValueError(f"{name} differed in a repeated trial")
            timing[name].append(float(elapsed))
    return {
        "input_dates": len(dates), "input_sha256": digest(source), "repetitions_per_trial": loops,
        "verified_native_requirements": examples,
        "seconds": {name: {"samples": values, "median": median(values)} for name, values in timing.items()},
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=lambda value: Path(value).resolve(strict=True), required=True)
    parser.add_argument("--archive", metavar=("PATH", "SHA256"), nargs=2, action="append", required=True)
    parser.add_argument("--loops", type=int, default=4000)
    args = parser.parse_args()
    if args.loops < 2:
        parser.error("--loops must be at least 2")
    with TemporaryDirectory(prefix="mizume-civil-dates-") as temporary:
        print(json.dumps(compare(args.binary, args.archive, args.loops, Path(temporary)), indent=2))


if __name__ == "__main__":
    main()
