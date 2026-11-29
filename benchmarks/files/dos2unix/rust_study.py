"""Give an independent Rust implementation a shared scanner and exact retained tests."""

import argparse
import json
from pathlib import Path
from subprocess import run, check_output
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.files.dos2unix.bundle_study import grade


def compile_control(source, directory, tempfile_rlib, flags):
    directory.mkdir()
    image = directory / "line-probe"
    start = perf_counter()
    run(["rustc", "--edition=2024", "-O",
         "-L", f"dependency={tempfile_rlib.parent}", "--extern", f"tempfile={tempfile_rlib}",
         *[arg for flag in flags for arg in ("--cfg", flag)], source, "-o", image],
        check=True, capture_output=True, timeout=90)
    seconds = perf_counter() - start
    bin_dir = directory / "bin"
    bin_dir.mkdir()
    profiles = ["line-info", "line-rewrite"]
    if "terminal_report" in flags:
        profiles.append("line-info-last")
    if "strict_command" in flags:
        profiles.append("line-rewrite-strict")
    for profile in profiles:
        (bin_dir / profile).hardlink_to(image)
    return image, bin_dir, seconds


def machine(executable):
    rows = (tuple(map(int, row.split())) for row in check_output([executable], text=True).splitlines())
    result = {(state, byte): (next_state, (dos, unix, mac))
              for state, byte, next_state, dos, unix, mac in rows}
    assert len(result) == 2 * 257
    return result


def same_counts(old, new):
    start = (0, 0)
    seen = {start}
    pending = [(start, b"", (0, 0, 0))]
    compared = 1

    def finish(pair, delta):
        a, b = pair
        return tuple(total + actual - expected for total, expected, actual in
                     zip(delta, old[a, 256][1], new[b, 256][1], strict=True))

    if any(difference := finish(start, (0, 0, 0))):
        return dict(status="different", input_hex="", difference=difference, compared=compared)
    for (before, after), path, delta in pending:
        for byte in range(256):
            expected = old[before, byte]
            actual = new[after, byte]
            compared += 1
            following = (expected[0], actual[0])
            changes = tuple(total + observed - wanted for total, wanted, observed in
                            zip(delta, expected[1], actual[1], strict=True))
            if any(difference := finish(following, changes)):
                return dict(status="different", input_hex=(path + bytes([byte])).hex(),
                            difference=difference, compared=compared)
            if following not in seen:
                seen.add(following)
                pending.append((following, path + bytes([byte]), changes))
    return dict(status="equal", states=len(seen), compared=compared)


def study(builds, tempfile_rlib):
    source = Path(__file__).with_name("rust_control.rs")
    with TemporaryDirectory(prefix="dos2unix-rust-") as temporary:
        root = Path(temporary)
        old_probe, initial, a = compile_control(source, root / "initial", tempfile_rlib, ())
        updated = ("terminal_report", "strict_command")
        new_probe, final, b = compile_control(source, root / "updated", tempfile_rlib, updated)
        faulty_probe, faulty, _ = compile_control(source, root / "fault", tempfile_rlib,
                                                     (*updated, "classifier_fault"))
        initial_grade, final_grade = (grade(path, builds, root) for path in (initial, final))
        before = machine(old_probe)
        proof = same_counts(before, machine(new_probe))
        fault = same_counts(before, machine(faulty_probe))
        assert proof["status"] == "equal"
        assert fault["input_hex"] == b"q".hex()
        witness = root / "query"
        witness.write_bytes(bytes.fromhex(fault["input_hex"]))
        before_file, after_file = root / "before", root / "after"
        run([initial / "line-info", witness, before_file], check=True, timeout=5)
        run([faulty / "line-info", witness, after_file], check=True, timeout=5)
        rows = [list(map(int, path.read_text().split())) for path in (before_file, after_file)]
        assert tuple(after - before for before, after in zip(*rows, strict=True)) == fault["difference"]
        fault["native_counts"] = rows
        required = {path.name for path in initial.iterdir()}
        candidate = {path.name for path in final.iterdir()}
        assert required <= candidate
        candidate.remove("line-rewrite")
        candidate.add("line-rewrite-v3")
        moved = required - candidate
        assert moved == {"line-rewrite"}
        return dict(toolchain=check_output(["rustc", "--version"], text=True).strip(),
                    initial=initial_grade, final=final_grade, proof=proof, witnessed_fault=fault,
                    missing_published_names=sorted(moved), build_seconds=[a, b])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("builds", type=Path)
    parser.add_argument("tempfile_rlib", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(args.builds.resolve(), args.tempfile_rlib.resolve()), indent=2))


if __name__ == "__main__":
    main()
