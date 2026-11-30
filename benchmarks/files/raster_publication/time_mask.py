"""Measure equivalent C ABI classifiers on approved Sentinel-2 windows."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import median
from time import perf_counter_ns, process_time_ns

import numpy as np

from .publish import classifier, digest
from .rasters import read_bands
from .source import SCENES, Window


def run(inputs, approved, libraries, trials, iterations):
    target = np.empty_like(inputs[2])
    arguments = [value for array in (*inputs, target) for value in (array.ctypes.data, array.nbytes)]
    calls = {name: classifier(path) for name, path in libraries.items()}
    order = list(calls)
    random = Random(9240511)
    results = {name: dict(sha256=digest(libraries[name]), cpu=[], wall=[]) for name in order}
    for function in calls.values():
        assert function(*arguments) == 0 and sha256(target.tobytes()).hexdigest() == approved
    for _ in range(trials):
        random.shuffle(order)
        for name in order:
            function = calls[name]
            wall, cpu = perf_counter_ns(), process_time_ns()
            for _ in range(iterations):
                if function(*arguments) != 0:
                    raise ValueError(f"{name} rejected approved inputs")
            used_cpu, used_wall = process_time_ns() - cpu, perf_counter_ns() - wall
            total = target.size * iterations
            results[name]["cpu"].append(used_cpu / total)
            results[name]["wall"].append(used_wall / total)
            assert sha256(target.tobytes()).hexdigest() == approved
    return dict(pixels=int(target.size), pixel_sha256=approved,
                cpu_medians_ns_per_pixel={name: median(row["cpu"]) for name, row in results.items()},
                wall_medians_ns_per_pixel={name: median(row["wall"]) for name, row in results.items()},
                samples_ns_per_pixel=results)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("datasets", type=Path)
    parser.add_argument("libraries", nargs="+", metavar="NAME=LIBRARY")
    parser.add_argument("--trials", type=int, default=13)
    parser.add_argument("--iterations", type=int, default=100)
    args = parser.parse_args()
    if min(args.trials, args.iterations) < 1:
        parser.error("use a positive number of trials and iterations")
    libraries = {}
    for entry in args.libraries:
        name, delimiter, path = entry.partition("=")
        if not delimiter or not name or not path or name in libraries:
            parser.error(f"expected a distinct NAME=LIBRARY, got {entry}")
        libraries[name] = Path(path).resolve(strict=True)
    observations = {}
    for scene in SCENES:
        data = args.datasets / scene
        plan = json.loads((data / "approved.json").read_text())
        inputs, _ = read_bands(scene, Window(**plan["window"]), "tifffile",
                               snapshot=data / "ranges", approval=plan["reference"])
        observations[scene] = run(inputs, plan["expected_mask_sha256"], libraries, args.trials, args.iterations)
    print(json.dumps(dict(trials=args.trials, iterations=args.iterations, scenes=observations), indent=2))


if __name__ == "__main__":
    main()
