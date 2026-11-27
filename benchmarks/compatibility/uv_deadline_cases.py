"""Generate public timeout probes from an independent, versioned uv policy."""

from argparse import ArgumentParser
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.compatibility.uv_network_timeouts import (
    BASE_SETTINGS, RELEASES, matches_deadline, observe_phase, observe_workflow, prepare_workflows, unpack,
)
from benchmarks.compatibility.uv_timeout_source import PUBLISH, build_source, extract_source, judge, replace


POLICY = Path(__file__).with_name("uv_deadline_policy.json")


def outcome(read, connect, settings, fallbacks):
    def resolve(binding):
        if isinstance(binding, int):
            return binding
        if settings[binding] is None:
            return resolve(fallbacks[binding])
        return settings[binding]

    read_time = resolve(read)
    if connect is None:
        return read_time, (False,)
    connect_time = resolve(connect)
    if connect_time == read_time:
        return read_time, (False, True)
    return min(connect_time, read_time), (connect_time < read_time,)


def distinguishes(expected, other):
    return expected[0] != other[0] or not set(expected[1]).intersection(other[1])


def settings_profiles(roles, seconds, fallbacks):
    for values in product(*(seconds + [None] if role in fallbacks else seconds for role in roles)):
        yield dict(zip(roles, values, strict=True))


def select_cases(cases, duties):
    eligible = [case for case in cases if case["covers"]]
    while duties:
        best = min(eligible, key=lambda case: (
            -len(duties & case["covers"]),
            case["wait_seconds"],
            tuple(value or 0 for value in case["settings"].values()),
        ))
        if not duties & best["covers"]:
            raise ValueError(f"cannot distinguish {sorted(duties)}")
        eligible.remove(best)
        duties -= best["covers"]
        yield {key: value for key, value in best.items() if key != "covers"}


def generate(policy):
    routes, seconds, fallbacks = (policy[name] for name in ("routes", "seconds", "fallbacks"))
    roles = sorted({spec[phase] for spec in routes.values() for phase in ("read", "connect")})
    if set(roles) != set(BASE_SETTINGS) or sorted(set(seconds)) != seconds or not all(0 < s < 8 for s in seconds):
        raise ValueError("unexpected roles or seconds for the loopback fixture")
    if any(role not in roles or source not in roles or source in fallbacks
           for role, source in fallbacks.items()):
        raise ValueError("a fallback must read a populated setting")

    groups = {}
    substitutions = [*roles, *seconds]
    for route, spec in routes.items():
        for phase in ("tls_handshake", "response_headers"):
            bindings = [spec["read"], spec["connect"] if phase == "tls_handshake" else None]
            alternatives = {
                f"slot_{position}:{alternate}": [*bindings[:position], alternate, *bindings[position + 1:]]
                for position, role in enumerate(bindings) if role is not None
                for alternate in substitutions if alternate != role
            }
            has_fallback = spec["read"] in fallbacks
            fallback_alternatives = {
                f"fallback:{alternate}": {**fallbacks, spec["read"]: alternate}
                for alternate in substitutions
                if has_fallback and alternate not in fallbacks and alternate != fallbacks[spec["read"]]
            }
            available = []
            for settings in settings_profiles(roles, seconds, fallbacks):
                expected = outcome(*bindings, settings, fallbacks)
                if len(expected[1]) != 1:
                    continue
                covers = {
                    change for change, variant in alternatives.items()
                    if distinguishes(expected, outcome(*variant, settings, fallbacks))
                }
                covers.update(
                    change for change, variant in fallback_alternatives.items()
                    if distinguishes(expected, outcome(*bindings, settings, variant))
                )
                if has_fallback:
                    covers.add("read_fallback" if settings[spec["read"]] is None else "read_override")
                if phase == "tls_handshake":
                    covers.add("connect_first" if expected[1] == (True,) else "read_first")
                available.append(dict(
                    settings=settings, wait_seconds=expected[0], connect_error=expected[1][0],
                    exit_code=spec["exit_code"], covers=covers,
                ))

            duties = set(alternatives) | fallback_alternatives.keys()
            if has_fallback:
                duties.update(("read_fallback", "read_override"))
            if phase == "tls_handshake":
                duties.update(("connect_first", "read_first"))
            groups[f"{route}/{phase}"] = list(select_cases(available, duties))
    return groups


def replay(root, binary, workflows, groups):
    if {label.partition("/")[0] for label in groups} != workflows.keys():
        raise ValueError("approved routes and executable fixtures differ")
    observations = {}
    for label, cases in groups.items():
        route, _, phase = label.partition("/")
        results = []
        for case in cases:
            observed = observe_phase(root, binary, workflows[route], phase, case["settings"])
            matches = (
                matches_deadline(observed, case["wait_seconds"])
                and observed["exit_code"] == case["exit_code"]
                and observed["connect_error"] == case["connect_error"]
            )
            results.append(dict(observed, matches=matches))
        observations[label] = results
    return observations


def source_variants(original):
    base_client = "crates/uv-client/src/base_client.rs"
    settings = "crates/uv-settings/src/lib.rs"
    yield "upstream", original
    yield "fixed_connect", {
        **original, base_client: replace(original[base_client], ".connect_timeout(connect_timeout)",
                                        ".connect_timeout(Duration::from_secs(1))"),
    }
    yield "fixed_upload_read", {
        **original, PUBLISH: replace(original[PUBLISH], ".read_timeout(environment.http_read_timeout_upload)",
                                     ".read_timeout(std::time::Duration::from_secs(2))", count=2),
    }
    yield "fixed_upload_fallback", {
        **original, settings: replace(original[settings], ".or(http_read_timeout)", ".or(Some(Duration::from_secs(2)))"),
    }


def inspect_source(root, source, workflows, groups):
    paths = (PUBLISH, "crates/uv-client/src/base_client.rs", "crates/uv-settings/src/lib.rs")
    original = {path: (source / path).read_text() for path in paths}
    affected = {
        "upstream": set(),
        "fixed_connect": {label for label in groups if label.endswith("/tls_handshake")},
        "fixed_upload_read": {label for label in groups if not label.startswith("index/")},
        "fixed_upload_fallback": {label for label in groups if not label.startswith("index/")},
    }
    results = {}
    for label, files in source_variants(original):
        for path, text in files.items():
            file = source / path
            if file.read_text() != text:
                file.write_text(text)
        built = build_source(source)
        assert built.returncode == 0, (label, built.stdout)
        binary = source / "target/debug/uv"
        legacy = {route: observe_workflow(root, binary, workflow) for route, workflow in workflows.items()}
        judge(label, legacy)
        generated = replay(root, binary, workflows, groups)
        detected = {case for case, values in generated.items() if any(not value["matches"] for value in values)}
        assert detected == affected[label], (label, detected, affected[label])
        if label == "fixed_upload_fallback":
            for group, checks in groups.items():
                assert all(obs["matches"] for check, obs in zip(checks, generated[group], strict=True)
                           if check["settings"]["UV_UPLOAD_HTTP_TIMEOUT"] is not None)
        results[label] = dict(legacy=legacy, generated=generated, failed_groups=sorted(detected))
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--archives", type=Path)
    mode.add_argument("--source-archive", type=Path)
    args = parser.parse_args()
    policy = POLICY.read_bytes()
    groups = generate(json.loads(policy))
    report = dict(policy_sha256=sha256(policy).hexdigest(), cases=groups)
    if args.archives:
        with TemporaryDirectory(prefix="mizume-uv-deadline-cases-") as path:
            root = Path(path).resolve()
            workflows = prepare_workflows(root)
            version = "0.10.0"
            binary = unpack(root, args.archives.resolve(), version, RELEASES[version])
            observed = replay(root, binary, workflows, groups)
            assert all(case["matches"] for group in observed.values() for case in group), observed
            report["observations"] = observed
    if args.source_archive:
        with TemporaryDirectory(prefix="mizume-uv-deadline-source-") as path:
            root = Path(path).resolve()
            workflows = prepare_workflows(root)
            source = extract_source(root, args.source_archive.resolve())
            report["source"] = inspect_source(root, source, workflows, groups)
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
