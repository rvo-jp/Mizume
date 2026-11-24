"""Prepare private source trees for native maintenance replays."""
from pathlib import Path
import subprocess
import tarfile


def extract(root, revision, project, archive_project):
    with tarfile.open(root / (revision + ".tar.gz")) as archive:
        for member in archive:
            name = Path(member.name).relative_to(archive_project + "-" + revision)
            if ".." in name.parts:
                raise ValueError("unexpected archive path")
            if member.isfile():
                path = project / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(archive.extractfile(member).read())
                if member.mode & 0o100:
                    path.chmod(path.stat().st_mode | 0o100)


def patch(project, delta, reverse=False):
    cmd = ["git", "apply", "--whitespace=nowarn"]
    if reverse:
        cmd.append("--reverse")
    subprocess.run([*cmd, "-"], cwd=project, input=delta, text=True, check=True)
