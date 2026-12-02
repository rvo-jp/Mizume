"""Issue the numeric SPG as a static archive and link the Python consumer."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
from subprocess import run
import sys
import sysconfig

from benchmarks.native.parquet_cents.construction import publish


def build(compiler, work, arrow_include):
    work.mkdir()
    issued = publish(compiler, work, static=True)
    source = Path(__file__).with_name("module.c")
    output = work / "_mizume_arrow_cents.abi3.so"
    link = ["-bundle", "-undefined", "dynamic_lookup", "-Wl,-exported_symbol,_PyInit__mizume_arrow_cents"]
    if sys.platform != "darwin":
        link = ["-shared", "-Wl,--exclude-libs,ALL"]
    run(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-fvisibility=hidden",
         "-DPy_LIMITED_API=0x030B0000", "-I", sysconfig.get_path("include"), "-I", arrow_include,
         "-I", work, *link, source, work / "parquet-cents.a", "-o", output], check=True)
    with output.open("rb") as file:
        digest = file_digest(file, "sha256").hexdigest()
    return {"numeric_archive": issued["artifact"], "verified": len(issued["verified_requirements"]),
            "extension": str(output), "extension_sha256": digest}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("compiler", "work", "arrow_include"):
        parser.add_argument(name, type=lambda item: Path(item).resolve())
    print(json.dumps(build(**vars(parser.parse_args())), indent=2))
