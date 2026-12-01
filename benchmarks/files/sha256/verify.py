"""Check the native streaming digest on release files and bounded I/O conditions."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
from select import select
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call


COMPONENT = ROOT / "apps/sha256-file/digest.component.json"
KNOWN = {
    "mizume-0.3.0-macos-arm64.tar.gz": "314d1314567a62df6d71c34b9c62e1a036a1e65da48921e233f0e42535efc2ea",
    "mizume-0.3.0-source.tar.gz": "b6d82d52c7aa078dddd2f6851c66dfe72f7fae78bc9200e391c91da95d1d99d4",
}


def digest(file):
    with file.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def native(tool, path, expected, content=None, timeout=30):
    result = run([tool, path], input=content, capture_output=True, check=False, timeout=timeout)
    assert (result.returncode, result.stderr, result.stdout) == (
        0, b"", expected.encode() + b"\n"
    ), (path, result.returncode, result.stdout, result.stderr)


def limits(compiler, graph, folder):
    active = json.loads(graph.read_bytes())
    (fold_id, fold), = ((int(i), n) for i, n in active["nodes"].items() if n["kind"] == "fold_file")
    (rule_id, rule), = ((int(i), n) for i, n in active["nodes"].items() if "file_read_limits" in n)
    fold["stdin_max_bytes"] = 193
    for limit in rule["file_read_limits"]:
        limit["max_bytes"] = 193
    edits = [dict(op="replace", id=fold_id, node=fold),
             dict(op="set_requirement_retained", id=rule_id, retained=False),
             dict(op="replace", id=rule_id, node=rule)]
    reply, receipt = call(compiler, graph, "deliver",
                          dict(revision=active["revision"], edits=edits, output="digest-limited"))
    assert not reply["isError"] and receipt["artifact"]["status"] == "published", receipt
    restricted = folder / "digest-limited"
    sample = folder / "sample.bin"
    for size in (193, 194):
        data = bytes((i * 5 + 123) % 256 for i in range(size))
        sample.write_bytes(data)
        for input_name, payload in ((sample, None), ("-", data)):
            if size == 193:
                native(restricted, input_name, sha256(data).hexdigest(), payload)
            else:
                observed = run([restricted,input_name], input=payload, capture_output=True, timeout=10)
                assert (observed.returncode, observed.stdout, observed.stderr) == (
                    65, b"", b'{"error":"limit_reached"}\n'), observed
    return True


def verify(compiler, releases, wide_length):
    with TemporaryDirectory(prefix="mizume-sha256-") as scratch:
        folder = Path(scratch).resolve()
        graph = folder / "full.spg.json"
        receipt = publish_component(compiler, graph, COMPONENT)
        tool = folder / "sha256-file"
        packages = {}
        for name, expected in KNOWN.items():
            archive = releases / name
            assert digest(archive) == expected
            native(tool, archive, expected)
            native(tool, "-", expected, archive.read_bytes())
            packages[name] = dict(bytes=archive.stat().st_size, sha256=expected)

        fragmented = folder / "fragmented"
        fragmented.mkdir()
        np = publish_component(compiler, fragmented / "hash.spg.json", COMPONENT,
                               max_fold_buffer_bytes=7)
        child = fragmented / "sha256-file"
        message = bytes(i % 251 for i in range(301))
        with Popen([child, "-"], stdin=PIPE, stdout=PIPE, stderr=PIPE) as pipe:
            pipe.stdin.write(message)
            pipe.stdin.flush()
            assert not select([pipe.stdout], [], [], 0.2)[0], "output became readable before EOF"
            out, errors = pipe.communicate(timeout=15)
        assert (pipe.returncode, errors, out) == (0, b"", sha256(message).hexdigest().encode()+b"\n")
        output = dict(
            package_hashes_from_file_and_stdin=packages,
            compiler_binary_sha256=digest(compiler), native_sha256=digest(tool), graph_sha256=digest(graph),
            acceptance_cases=len(receipt["verified_requirements"]),
            acceptance_with_7_byte_window=len(np["verified_requirements"]),
            waited_for_eof=True, exact_and_shortened_budgets_verified=limits(compiler, graph, folder),
        )
        if wide_length:
            sparse = folder / "wide.bin"
            with sparse.open("wb") as stream:
                stream.truncate((1 << 29) + 1)
            expected = digest(sparse)
            native(tool, sparse, expected, timeout=120)
            output["wide_bit_length"] = dict(bytes=sparse.stat().st_size, sha256=expected)
        return output


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("release_files", type=Path)
    parser.add_argument("--wide-length", action="store_true")
    args = parser.parse_args()
    print(json.dumps(verify(args.compiler, args.release_files, args.wide_length), indent=2))


if __name__ == "__main__":
    main()
