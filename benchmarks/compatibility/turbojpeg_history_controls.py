"""Source CI controls that reuse the checked-in single-call test manifest."""

from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.turbojpeg_header_state import header_examples
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, library_name, loader_name


BASE = Path(__file__).parent
LANGUAGES = ("rust", "cpp")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def install_suite(root, fixtures, parameters):
    root.mkdir()
    driver = root / "probe"
    command(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror",
             BASE / "turbojpeg_history_driver.c", *(["-ldl"] if LINUX else []), "-o", driver], root)
    (root / "parameters.rs").write_text("".join(
        f"const {name}: c_int = {value};\n" for name, value in parameters.items() if name != "TJPF_RGB"
    ))
    cases = []
    for description, data, axis, expected in header_examples(fixtures):
        name = sha256(data).hexdigest() + ".jpg"
        (root / name).write_bytes(data)
        cases.append(dict(description=description, fixture=name, axis=axis, expected=expected))
    (root / "approved.json").write_text(json.dumps(dict(cases=cases, driver_sha256=digest(driver))))
    git(root, "init", "--quiet")
    git(root, "add", "--", "approved.json", *sorted({case["fixture"] for case in cases}))
    git(root, "commit", "--quiet", "-m", "Approve the single-call tests")
    return git(root, "rev-parse", "HEAD").stdout.strip()


def build_control(language, suite, staging, archive, include, output):
    source = BASE / f"turbojpeg_history_control.{'rs' if language == 'rust' else 'cpp'}"
    flag = "-soname" if LINUX else "-install_name"
    linker = f"-Wl,{flag},{loader_name(output.name)}"
    if language == "cpp":
        command(["clang++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", *SHARED_COMPILER_OPTIONS,
                 "-I", include, source, archive, linker, "-o", output], staging)
    else:
        staged_source = staging / source.name
        copyfile(source, staged_source)
        copyfile(suite / "parameters.rs", staging / "parameters.rs")
        command(["rustc", "--edition=2024", "--crate-type=cdylib", "-O", "-D", "warnings", staged_source,
                 "-C", f"link-arg={archive}", "-C", f"link-arg={linker}", "-o", output], staging)


def observe(driver, candidate, root, cases):
    arguments = [str(value) for case in cases for value in (root / case["fixture"], case["axis"])]
    actual = [int(value) for value in command([driver, candidate, *arguments], root).splitlines()]
    if len(actual) != len(cases):
        raise ValueError("source test driver did not produce an observation for each call", actual)
    for case, result in zip(cases, actual, strict=True):
        if case["expected"] != result:
            return dict(ordered_examples=[case["description"] for case in cases],
                        expected=case["expected"], actual=result)
    return None


def deliver(language, suite, approval, include, archive, output, *, history, preview):
    driver = suite / "probe"
    manifest = json.loads(git(suite, "show", f"{approval}:approved.json").stdout)
    if digest(driver) != manifest["driver_sha256"] or digest(archive) != archive.stem:
        raise ValueError("a pinned driver or dependency changed")
    cases = manifest["cases"]
    contents = {}
    for name in sorted({case["fixture"] for case in cases}):
        path = suite / name
        contents[name] = path.read_bytes()
        if sha256(contents[name]).hexdigest() != path.stem:
            raise ValueError("a pinned fixture changed", name)
    # Use the same stable, fail-fast order as the graph's native verifier.
    cases.sort(key=lambda case: (contents[case["fixture"]], case["axis"]))
    with TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary)
        candidate = staging / output.name
        build_control(language, suite, staging, archive, include, candidate)
        fingerprint = digest(candidate)
        for case in cases:
            if refusal := observe(driver, candidate, suite, (case,)):
                return dict(status="rejected_single", refusal=refusal)
        pairs = 0
        if history:
            for pair in product(cases, repeat=2):
                if refusal := observe(driver, candidate, suite, pair):
                    return dict(status="rejected_history", refusal=refusal)
                pairs += 1
        if digest(candidate) != fingerprint or digest(driver) != manifest["driver_sha256"]:
            raise ValueError("the candidate or driver changed after testing")
        if not preview:
            os.link(candidate, output)
            if digest(output) != fingerprint:
                raise ValueError("publication did not preserve the tested bytes")
    return dict(status="verified" if preview else "published", single=len(cases), pairs=pairs)


def run_control(language, suite, approval, include, fresh, cached, root):
    root.mkdir()
    observations = {}
    seconds = {}
    for phase, archive, history, preview in (
        ("cached_isolated", cached, False, True),
        ("fresh_isolated", fresh, False, True),
        ("cached_guarded", cached, True, False),
        ("fresh_guarded", fresh, True, False),
    ):
        output = root / library_name(phase)
        start = monotonic()
        observations[phase] = deliver(language, suite, approval, include, archive, output, history=history, preview=preview)
        seconds[phase] = monotonic() - start
        if output.exists() != (observations[phase]["status"] == "published"):
            raise ValueError("publication disagrees with the release report", observations[phase])
    return observations, seconds
