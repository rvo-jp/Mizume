"""Replay every published mini-SWE-agent configuration graded successful on both paging changes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import tempfile
from urllib.request import urlopen

from bat_paging import KEYS, build, official_tests, probe, probe_environment, scenarios
from native_source import extract, patch

INDEX_REV = "8fa0575cea71b5258b6cd211ee0a3f42a2f5fa1e"
FLASH = "20260902_mini-v2.4.6_gemini-3-5-flash"
FLASH_REV = "8dcca98587e7f698753903e3b1747eb5dc013cb1"
# Pin the external trajectories before applying their source patches.
HASHES = {
    "20260213_mini-v2.0.0a0_claude-4-5-haiku": (
        "fc820257bca14c8e2df6822b2703e923c066566d9786a1e3a88791813a582f3a",
        "0e64fcace0e198cc988baade389e8f34dc32cca9e9cffff53d7a38985247a09e"),
    "20260213_mini-v2.0.0a0_claude-4-5-opus": (
        "fa581c96e3610fd3914d7410a5d76378c84ec086c98fa2279048230d2e6738e7",
        "fe334463e7ddc66c852e932c1a64e790b054ca97fbd2f14b19359ad69f55b5d5"),
    "20260213_mini-v2.0.0a0_gemini-3-pro": (
        "7790033e38b98416a069b175bb6ded1aea447d256adfd801447ae1fcb657e17a",
        "4bf5a469b4be5e3f100ef40a248d8bd8a912c02ca1732c6b1c98f527c495978d"),
    FLASH: (
        "97403e5aa60ec1a3a0b037ef720eb415e03fafab5371b8f1c7ae32c764cf5d24",
        "10b193577ac2168ca84ec37b4b533a9d5bc60a3e034c0c4d1a15719ec56f5015"),
}


def record(path, url, fetch):
    if fetch and not path.is_file():
        with urlopen(url, timeout=60) as response:
            data = response.read()
        json.loads(data)
        path.write_bytes(data)
    return path.read_bytes()


def replay(root, task, scores, fetch):
    key = task["instance_id"]
    cases = scenarios()
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        env = probe_environment(work)
        project = work / "bat"
        extract(root, task["base_commit"], project, "bat")
        patch(project, task["test_patch"])
        identical = {}
        for run, hashes in HASHES.items():
            url = (f"https://raw.githubusercontent.com/SWE-bench/{run}/{FLASH_REV}/trajs/{key}.traj.json"
                   if run == FLASH else
                   f"https://swe-bench-submissions.s3.amazonaws.com/multilingual/{run}/trajs/{key}/{key}.traj.json")
            raw = record(root / f"{run}-{key}.traj.json", url, fetch)
            if sha256(raw).hexdigest() != hashes[KEYS.index(key)]:
                raise ValueError("unrecognized trajectory: " + run + "/" + key)
            trace = json.loads(raw)
            responses = [m["extra"]["response"] for m in trace["messages"] if m.get("extra", {}).get("response")]
            if (len(responses) != scores[run][key]["api_calls"] or
                    len(responses) != trace["info"]["model_stats"]["api_calls"] or
                    trace["info"]["exit_status"] != "Submitted"):
                raise ValueError("incomplete trace: " + run + "/" + key)
            model, = {r["model"] for r in responses}
            tokens = sum(r["usage"]["prompt_tokens"] for r in responses)
            delta = trace["info"]["submission"]
            digest = sha256(delta.encode()).hexdigest()
            if digest not in identical:
                patch(project, delta)
                native = probe(build(project), env, work, cases)
                native["official"] = official_tests(project, task)
                patch(project, delta, reverse=True)
                identical[digest] = native
            results[run] = dict(native=identical[digest], patch_sha256=digest, model=model,
                                calls=len(responses), input=tokens)
    return results


def distinguishing_indices(rows, cases):
    """Fewest fixed inputs that distinguish every pair of distinct observed rows."""
    pairs = set(combinations(range(len(rows)), 2))
    partitions = {}
    for i, (word, split, tty) in enumerate(cases):
        apart = frozenset((a, b) for a, b in pairs if rows[a][i] != rows[b][i])
        rank = (len(word), split != 0, tty, i)
        if apart and (apart not in partitions or rank < partitions[apart]):
            partitions[apart] = rank
    for size in range(len(rows)):
        for group in combinations(sorted(partitions, key=partitions.get), size):
            if set().union(*group) == pairs:
                return [partitions[g][-1] for g in group]
    raise ValueError("could not distinguish observed classes")


def distinguishing_cases(candidates):
    classes = {}
    for name, record in sorted(candidates.items()):
        classes.setdefault(record["native"]["observations"], []).append(name)
    cases = scenarios()
    indices = distinguishing_indices(list(classes), cases)
    return dict(probes=[dict(index=i, args=cases[i][0], config_prefix=cases[i][1],
                             tty=cases[i][2]) for i in indices],
                outcomes=[dict(runs=names, outputs=[int(row[i]) for i in indices])
                          for row, names in classes.items()])


def submission_scores(root, keys, fetch):
    url = "https://api.github.com/repos/SWE-bench/experiments/contents/evaluation/multilingual?ref=" + INDEX_REV
    entries = json.loads(record(root / "public-multilingual-index.json", url, fetch))
    scores = {}
    for run in sorted(e["name"] for e in entries if e["type"] == "dir"):
        url = (f"https://raw.githubusercontent.com/SWE-bench/experiments/{INDEX_REV}/evaluation/multilingual/"
               f"{run}/per_instance_details.json")
        data = json.loads(record(root / f"details-{run}.json", url, fetch))
        scores[run] = {key: {field: data[key][field] for field in ("resolved", "api_calls")} for key in keys}
    return scores


def run(root, fetch):
    scores = submission_scores(root, KEYS, fetch)
    winners = {name for name, row in scores.items() if all(r["resolved"] for r in row.values())}
    if winners != HASHES.keys():
        raise ValueError("selected runs differ from the frozen cohort")
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root / "bat-tasks.json").read_text())["rows"]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {key: pool.submit(replay, root, tasks[key], scores, fetch) for key in KEYS}
        states = {key: job.result() for key, job in futures.items()}
    return dict(index_revision=INDEX_REV, catalog=scores, states=states,
                distinguishing={k: distinguishing_cases(v) for k, v in states.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--fetch", action="store_true", help="obtain missing public records")
    args = parser.parse_args()
    print(json.dumps(run(args.root, args.fetch), indent=2, sort_keys=True))
