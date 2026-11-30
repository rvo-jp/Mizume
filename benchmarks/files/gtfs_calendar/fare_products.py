"""Check the fare profile and establish an independent exact-value oracle."""

import csv
from decimal import Decimal, localcontext
import json
from subprocess import run


IDENTITY = ("fare_product_id", "rider_category_id", "fare_media_id")
FIELDS = (*IDENTITY, "fare_product_name", "currency", "amount")


def usd_minor_units(amount):
    with localcontext() as context:
        context.prec = max(28, len(amount) + 2)
        cents = Decimal(amount) * 100
    if not 0 <= cents <= 2**64 - 1 or cents != cents.to_integral_value():
        raise ValueError(f"amount cannot be represented as minor units: {amount}")
    return int(cents)


def prepare_fares(program, source, for_import, expected):
    checked = run([program, source], capture_output=True, timeout=30)
    if checked.returncode or checked.stderr:
        raise ValueError(f"the native fare check failed: {checked.stderr.decode('utf-8', 'replace').strip()}")
    observed = []
    amounts = []
    with source.open(encoding="utf-8-sig", newline="") as raw, \
            for_import.open("x", encoding="utf-8", newline="") as prepared:
        reader = csv.DictReader(raw, strict=True)
        present = reader.fieldnames or []
        if any(present.count(name) > 1 for name in FIELDS) or not {
            "fare_product_id", "currency", "amount",
        }.issubset(present):
            raise ValueError("the fare product header lacks an unambiguous identity or amount")
        writer = csv.writer(prepared)
        writer.writerow(FIELDS)
        for row in reader:
            values = [row.get(name, "") for name in FIELDS]
            if not values[0] or values[-2] != "USD":
                raise ValueError("expected a fare product ID and USD currency")
            cents = usd_minor_units(values[-1])
            amounts.append(cents)
            observed.append((*values[:-1], str(cents)))
            writer.writerow(values)
    summary = {"records": len(amounts), "min_cents": min(amounts, default=None),
               "max_cents": max(amounts, default=None)}
    if json.loads(checked.stdout) != summary:
        raise ValueError("the native fare report differs from the independently observed amounts")
    with expected.open("a", encoding="utf-8", newline="\n") as stream:
        for row in sorted(observed):
            stream.write("fare\t" + json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    return len(amounts)
