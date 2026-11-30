"""Check the exact native minor-unit conversions against MBTA's published amounts."""

from argparse import ArgumentParser
from collections import Counter
import csv
from decimal import Decimal, localcontext
from io import BytesIO, TextIOWrapper
import json
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.support import GraphEdits, ROOT, call, submit

from .mbta_import import verified_archive


def compare(binary, archives, directory):
    product = directory / "product"
    product.mkdir()
    component = ROOT / "apps/gtfs-fare-check/fare.component.json"
    released = publish_component(binary, product / "app.spg.json", component)
    executable = product / component.parent.name
    fare_file = product / "fare_products.txt"
    graph = directory / "numeric.spg.json"
    copyfile(ROOT / "stdlib/numeric.spg.json", graph)
    snapshot, = submit(binary, graph, [{"op": "inspect"}])
    nodes = snapshot["nodes"]
    module, = [node for node in nodes.values()
               if node["kind"] == "module" and node["name"] == "fixed_decimal"]
    function, = module["exports"]
    result_type = nodes[str(function)]["returns"]["sum"]
    success, = [variant for variant in nodes[str(result_type)]["variants"]
                if nodes[str(variant)]["name"] == "parsed"]
    edits = GraphEdits(revision=snapshot["revision"], next_id=snapshot["next_id"])
    counts = {}
    unique = set()
    for path, checksum in archives:
        with verified_archive(Path(path).resolve(), checksum) as feed:
            contents = feed.read("fare_products.txt")
        with TextIOWrapper(BytesIO(contents), encoding="utf-8-sig", newline="") as source:
            currencies = Counter()
            exact_amounts = []
            for row in csv.DictReader(source, strict=True):
                amount = row["amount"]
                currency = row["currency"]
                currencies[currency] += 1
                if currency != "USD":
                    raise ValueError(f"unsupported currency in MBTA input: {currency}")
                with localcontext() as context:
                    context.prec = max(28, len(amount) + 2)
                    cents = Decimal(amount) * 100
                if cents != cents.to_integral_value() or not 0 <= cents <= 2**64 - 1:
                    raise ValueError(f"amount cannot be represented as minor units: {amount}")
                expected = int(cents)
                exact_amounts.append(expected)
                unique.add(amount)
                edits.node(
                    "requirement", targets=[function], retained=True,
                    statement=f"Preserve the exact USD amount for {row['fare_product_id']}",
                    inputs=[list(amount.encode("ascii")), {"size": 2}],
                    expected_result={"sum": result_type, "variant": success,
                                     "payload": {"size": str(expected)}},
                )
            if not currencies:
                raise ValueError(f"no fares in {path}")
        fare_file.write_bytes(contents)
        checked = run([executable, fare_file], capture_output=True, check=True, timeout=20)
        expected_report = {"records": len(exact_amounts), "min_cents": min(exact_amounts),
                           "max_cents": max(exact_amounts)}
        if checked.stderr or json.loads(checked.stdout) != expected_report or fare_file.read_bytes() != contents:
            raise ValueError(f"the native file report differs for {path}")
        counts[Path(path).name] = {"sha256": checksum, "currencies": dict(currencies),
                                  "native_cli_report": expected_report}
    edits.commit(binary, graph)
    reply, verified = call(binary, graph, "verify", {"strict": True, "summary": True})
    if reply["isError"] or verified["native_checks"] != (
        len(edits.requests) - 1 + sum(node["kind"] == "requirement" for node in nodes.values())
    ):
        raise ValueError(verified)
    return {"archives": counts, "distinct_amount_spellings": len(unique),
            "checked_native_requirements": verified["native_checks"],
            "app_publication_examples": len(released["verified_requirements"])}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--archive", action="append", required=True, nargs=2,
                        metavar=("PATH", "SHA256"))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-fare-amounts-") as temporary:
        print(json.dumps(compare(args.binary.resolve(), args.archive, Path(temporary)), indent=2))


if __name__ == "__main__":
    main()
