"""Exercise one C++ commit adapter across the five ZIP mutations used by Ark."""

import json
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def compile_control(root):
    flags = shlex.split(subprocess.check_output(["pkg-config", "--cflags", "--libs", "libzip"], text=True))
    binary = root / "control"
    source = Path(__file__).with_suffix(".cpp")
    command = ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", source, *flags]
    subprocess.run([*command, "-o", binary], check=True)
    misuse = root / "ignore.cpp"
    misuse.write_text(f'#include "{source}"\nvoid ignore(Archive &a) {{ complete(a); }}\n')
    includes = shlex.split(subprocess.check_output(["pkg-config", "--cflags", "libzip"], text=True))
    diagnostic = subprocess.run(
        ["clang++", "-std=c++17", "-Werror=unused-result", "-fsyntax-only", *includes, misuse],
        capture_output=True, text=True, check=False,
    )
    assert diagnostic.returncode and "nodiscard" in diagnostic.stderr, diagnostic.stderr
    return binary


def observe(binary, root, operation, scenario):
    folder = root / f"{operation}-{scenario}"
    folder.mkdir()
    output = subprocess.check_output([binary, operation, scenario], cwd=folder, text=True, timeout=5)
    *notifications, receipt = output.splitlines()
    assert all(message == "completed" for message in notifications), output
    result = json.loads(receipt)
    with ZipFile(folder / "archive.zip") as archive:
        assert archive.testzip() is None
        files = {item.filename: archive.read(item).decode("ascii") for item in archive.infolist()}
        assert len(files) == len(archive.infolist())
        return dict(operation=operation, scenario=scenario, **result, notification_count=len(notifications),
                    comment=archive.comment.decode("ascii"), members=files)


def main():
    original_members = {"original.txt": "saved", "spare.txt": "spare"}
    committed_members = {
        "add": {**original_members, "added.txt": "new"},
        "delete": {"spare.txt": "spare"},
        "comment": original_members,
        "move": {"moved.txt": "saved", "spare.txt": "spare"},
        "copy": {**original_members, "copied.txt": "saved"},
    }
    with TemporaryDirectory(prefix="mizume-libzip-commit-") as directory:
        root = Path(directory)
        binary = compile_control(root)
        rows = [observe(binary, root, operation, scenario)
                for operation in committed_members
                for scenario in ("success", "cancel")]
    for row in rows:
        committed = row["scenario"] == "success"
        operation = row["operation"]
        assert row["complete"] == committed, row
        assert row["cancelled"] == (not committed), row
        assert row["notification_count"] == int(committed), row
        assert row["same_archive_bytes"] == (not committed), row
        assert row["members"] == (committed_members[operation] if committed else original_members), row
        assert row["comment"] == ("annotated" if committed and operation == "comment" else ""), row
    print(json.dumps(dict(ignoring_commit_is_rejected=True, cases=rows), indent=2))


if __name__ == "__main__":
    main()
