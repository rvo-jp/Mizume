"""Issue the Mizume part, then package its CPython extension for an existing consumer."""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
from shutil import copyfile
from subprocess import PIPE, run
import sys
from tempfile import TemporaryDirectory

from benchmarks.support import ROOT


def sha(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def wheel(compiler, output, arrow_include):
    env = os.environ.copy()
    if sys.platform == "darwin":
        env["MACOSX_DEPLOYMENT_TARGET"] = "26.0"
    output.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=output, prefix=".arrow-wheel-") as temporary:
        stage = Path(temporary)
        source = Path(__file__).with_name("wheel_project")
        project = stage / "project"
        package = project / "mizume_arrow_cents"
        package.mkdir(parents=True)
        for path in ("pyproject.toml", "setup.cfg", "setup.py", "mizume_arrow_cents/__init__.py"):
            copyfile(source / path, project / path)
        issued = run([sys.executable, "-m", "benchmarks.native.arrow_cents_python.build",
                      compiler, project / "native", arrow_include],
                     env=env, check=True, stdout=PIPE)
        receipt = json.loads(issued.stdout)
        copyfile(ROOT / "LICENSE", project / "LICENSE")
        copyfile(source.parent.parent / "parquet_cents" / "report.py",
                 package / "_report.py")
        run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
             "--no-index", "--wheel-dir", stage, project], env=env, check=True, stdout=sys.stderr)
        [archive] = stage.glob("*.whl")
        destination = output / archive.name
        result = {
            "wheel": str(destination),
            "wheel_sha256": sha(archive),
            "spg_sha256": sha(project / "native" / "cents.spg.json"),
            "numeric_archive_sha256": receipt["numeric_archive"]["sha256"],
            "verified": receipt["verified"],
            "extension_sha256": receipt["extension_sha256"],
        }
        os.link(archive, destination)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("compiler", "output", "arrow_include"):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    print(json.dumps(wheel(**vars(parser.parse_args())), indent=2))
