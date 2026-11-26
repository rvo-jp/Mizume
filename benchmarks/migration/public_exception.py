"""Exercise an approved route exception and a later wrapper regression on actual public migration submissions."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS, INPUTS, ROOT
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_replay import digest, restore, sources
from benchmarks.migration.public_migration import check, inject_in_copy
from benchmarks.recovery.recovery_examples import ORIGIN, SOURCE_DIR, handoffs


def change_graph_default(source, binary, caller, previous, value):
    revision = json.loads(source.read_bytes())["revision"]
    edit = {"op":"change_call_argument","caller":caller,"callee":"fee_with_delta","parameter":"delta",
            "from":previous,"to":value}
    status, receipt = call(binary, source, "apply", {"revision":revision,"edits":[edit]})
    if status["isError"] or receipt["refactorings"][0]["updated_calls"] != 1:
        raise ValueError("expected one direct call change")


def change_route(arm, root, binary, offset):
    """Reference change for the direct, literal calls in the published fixtures."""
    source = root / ARTIFACTS[arm]
    route = f"route_{offset:04d}"
    if arm == "mizume":
        change_graph_default(source, binary, route, 3, -2)
    else:
        old = (f"pub fn {route}(n: i32) -> i32 {{ rates::fee_with_delta(n.wrapping_add({offset}), 3) }}"
               if arm == "rust" else f"std::int32_t {route}(std::int32_t n) {{ return rates::fee_with_delta(n + {offset}, 3); }}")
        lines = source.read_bytes().splitlines(keepends=True)
        positions = [i for i,line in enumerate(lines) if line.rstrip(b"\r\n") == old.encode()]
        if len(positions) != 1:
            raise ValueError("cannot isolate the submitted route in the text fixture")
        index, = positions
        lines[index] = lines[index].replace(b", 3)", b", -2)")
        source.write_bytes(b"".join(lines))


def check_stage(arm, project, binary, callers, unrelated, failures):
    observed = check(arm, project, binary, callers, unrelated, True, exception=callers-1)
    groups = {"legacy","adjustable","routes","exception"} | ({"reserves"} if unrelated else set())
    if set(observed) != {"ordinary","substitute_new","substitute_old"} or any(set(v) != groups for v in observed.values()):
        raise ValueError("missing external client group or substitution")
    for variant, values in observed.items():
        for group, checks in values.items():
            if checks != [(variant,group) not in failures]*len(INPUTS):
                raise ValueError(f"unexpected {variant}.{group} verdict")
    return observed


def replay(binary):
    origin = handoffs(ORIGIN)
    yield {"origin_sha256":hashlib.sha256(ORIGIN.read_bytes()).hexdigest(),
           "binary_sha256":hashlib.sha256(binary.read_bytes()).hexdigest()}
    for (rep, arm), row in sorted(origin.items()):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            restore(SOURCE_DIR, row["handoff_sha256"], root)
            change_route(arm, root, binary, 199)
            accepted = sources(root, arm)
            approved_checks = check_stage(arm, root, binary, 200, 200, set())
            inject_in_copy(arm, root, binary)
            fault = digest(sources(root, arm))
            # The substitute_old probe replaces the broken wrapper. The real and substitute_new
            # paths still expose its changed default, while all 200 routes retain their policies.
            faulty_checks = check_stage(arm, root, binary, 200, 200, {("ordinary","legacy"),("substitute_new","legacy")})
            if arm == "mizume":
                name = ARTIFACTS[arm]
                change_graph_default(root/name, binary, "fee", -3, 3)
                expected = json.loads(accepted[name])
                expected["revision"] += 2
                if json.loads((root/name).read_bytes()) != expected:
                    raise ValueError("repair did not preserve the approved exception graph")
            else:
                name = "legacy.rs" if arm == "rust" else "legacy.cpp"
                (root/name).write_bytes(accepted[name])
                if sources(root, arm) != accepted:
                    raise ValueError("wrapper-only repair did not preserve the approved exception source")
            repaired = digest(sources(root, arm))
            repaired_checks = check_stage(arm, root, binary, 200, 200, set())
            yield {"repetition":rep,"arm":arm,"migration_sha256":row["handoff_sha256"],"exception_sha256":digest(accepted),
                   "faulty_sha256":fault,"repaired_sha256":repaired,"approved_checks":approved_checks,
                   "faulty_checks":faulty_checks,"repaired_checks":repaired_checks}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    for record in replay(parser.parse_args().binary.resolve()):
        print(json.dumps(record), flush=True)
