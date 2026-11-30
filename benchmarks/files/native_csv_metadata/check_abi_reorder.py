"""Run one compiled C client against three layouts of the same public symbol."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


def run(arguments, **options):
    result = subprocess.run(arguments, text=True, stdout=subprocess.PIPE, **options)
    if result.returncode:
        raise RuntimeError(f"{arguments[0]} exited {result.returncode}: {result.stdout}")
    return result.stdout


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def probe(client, library):
    layout, result = run([client, library]).splitlines()
    return {
        "sha256": digest(library),
        "client_layout": [int(value) for value in layout.split()],
        "result": [int(value) for value in result.split()],
    }


def check(compiler, work, report):
    source = Path(__file__).resolve().parent
    suffix = {"Darwin": "dylib", "Linux": "so"}[platform.system()]
    library = f"libcolumns.{suffix}"
    run(["sh", source / "build_and_check.sh", compiler, work])
    baseline_graph = work / "standard/columns.spg.json"
    baseline = work / "direct"
    layout_file = baseline / "public-layout.json"
    layout = json.loads(layout_file.read_bytes())
    flags = ["-ldl"] if suffix == "so" else []

    def compile_client(include, output):
        run(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", include,
             source / "reorder_client.c", *flags, "-o", output])

    client = work / "original-client"
    compile_client(baseline, client)
    client_hash = digest(client)

    revised_graph = work / "revised.spg.json"
    shutil.copyfile(baseline_graph, revised_graph)
    graph = json.loads(baseline_graph.read_bytes())
    record = graph["nodes"][str(layout["record"])]
    fields = {member["name"]: member["id"] for member in layout["fields"]}
    first = record["fields"].index(fields["first_start"])
    second = record["fields"].index(fields["second_start"])
    record["fields"][first], record["fields"][second] = record["fields"][second], record["fields"][first]
    edit = {"op": "replace", "id": layout["record"], "node": record}
    applied = json.loads(run([compiler, "call", revised_graph, "apply", json.dumps({
        "revision": graph["revision"], "verify": True, "edits": [edit],
    })]))
    original = json.loads((work / "standard/delivery.json").read_bytes())
    preserved_conditions = sorted(
        int(identifier) for identifier, node in graph["nodes"].items()
        if node["kind"] == "requirement" and node.get("retained")
    )
    assert original["verified_requirements_count"] == len(preserved_conditions) == 9
    assert sorted(applied["verified_requirements"]) == preserved_conditions

    revised_ir = work / "revised.ll"
    capture = os.environ | {
        "PATH": str(work / "capture") + os.pathsep + os.environ["PATH"],
        "MIZUME_CAPTURE_CLANG": shutil.which("clang"),
        "MIZUME_CAPTURE_LLVM": str(revised_ir),
    }
    run([compiler, "call", revised_graph.name, "build",
         json.dumps({"artifact": "object", "output": "revised.o"})], env=capture, cwd=work)
    naive, stable = work / "naive", work / "stable"
    run(["sh", source / "build_record.sh", revised_graph, revised_ir, naive])
    run(["sh", source / "build_record.sh", revised_graph, revised_ir, stable, "--public-layout", layout_file])
    header = "mizume_csv_record.h"
    assert (naive / header).read_bytes() != (baseline / header).read_bytes()
    assert (stable / header).read_bytes() == (baseline / header).read_bytes()

    old = probe(client, baseline / library)
    unordered = probe(client, naive / library)
    preserved = probe(client, stable / library)
    assert old["result"] == preserved["result"] == [0, 2, 0, 4, 5, 17]
    assert unordered["result"] == [0, 2, 5, 4, 0, 17]
    assert digest(client) == client_hash

    recompiled_client = work / "recompiled-client"
    compile_client(naive, recompiled_client)
    recompiled = probe(recompiled_client, naive / library)
    assert recompiled["result"] == old["result"]
    assert recompiled["client_layout"][:2] == old["client_layout"][:2]
    assert recompiled["client_layout"][4] == old["client_layout"][6]
    assert recompiled["client_layout"][6] == old["client_layout"][4]

    rejected = []
    variants = {
        "field_missing_from_record": lambda descriptor: descriptor["fields"][0].update(id=0),
        "field_repeated": lambda descriptor: descriptor["fields"].append(descriptor["fields"][0]),
        "field_type_changed": lambda descriptor: descriptor["fields"][0].update(ty="size"),
        "record_identity_changed": lambda descriptor: descriptor.update(record=0),
    }
    invalid = work / "invalid-layout.json"
    for label, alter in variants.items():
        descriptor = deepcopy(layout)
        alter(descriptor)
        invalid.write_text(json.dumps(descriptor))
        failure = subprocess.run(
            ["sh", source / "build_record.sh", revised_graph, revised_ir, work / label,
             "--public-layout", invalid], text=True, capture_output=True,
        )
        assert failure.returncode == 2 and "public layout does not match" in failure.stderr
        assert not (work / label).exists()
        rejected.append(label)

    report.write_text(json.dumps({
        "system": platform.system(),
        "machine": run(["file", "-b", client]).strip(),
        "compiler_sha256": digest(compiler),
        "original_client_sha256": client_hash,
        "original_header_sha256": digest(baseline / header),
        "revised_header_sha256": digest(stable / header),
        "original_layout": layout,
        "revised_internal_field_ids": record["fields"],
        "verified_requirements": applied["verified_requirements"],
        "original": old,
        "revised_inferred_order": unordered,
        "revised_preserved_order": preserved,
        "recompiled_against_inferred_order": recompiled,
        "rejected": rejected,
    }, indent=2) + "\n")


if __name__ == "__main__":
    check(*(Path(argument).resolve() for argument in sys.argv[1:]))
