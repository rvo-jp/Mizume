"""Save a successful tree-audit receipt in a directory outside the input tree."""

from argparse import ArgumentParser
from contextlib import ExitStack, contextmanager, suppress
import os
from pathlib import Path
from secrets import token_hex
import stat
import subprocess
import sys

DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW


class ReportConflict(ValueError):
    pass


def identity(info):
    return info.st_dev, info.st_ino


@contextmanager
def directory(path, *, parent=None):
    fd = os.open(path, DIRECTORY, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def verify_ancestry(start, excluded):
    """Check the destination parent through real directory identities."""
    current = os.dup(start)
    try:
        for _ in range(1024):
            here = identity(os.fstat(current))
            if here == excluded:
                raise ReportConflict("report directory belongs to the input tree")
            parent = os.open("..", DIRECTORY, dir_fd=current)
            old, current = current, parent
            os.close(old)
            if identity(os.fstat(current)) == here:
                return
        raise ReportConflict("report ancestry exceeds its traversal limit")
    finally:
        os.close(current)


def require_normal_destination(parent, name, inputs):
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or identity(info) in inputs:
        raise ReportConflict("report destination is special or aliases an input file")


def check_receipt(contents, approval):
    if len(contents) > 200 or not contents.endswith(b"\n"):
        raise OSError("auditor returned an invalid receipt")
    fields = contents[:-1].split(b"\t")
    if (len(fields) != 6 or fields[:2] != [b"tree-audit", b"1"]
            or any(len(value) != 64 or any(c not in b"0123456789abcdefABCDEF" for c in value)
                   for value in fields[2:4])
            or fields[3].lower() != approval.encode("ascii").lower()
            or not all(value.isdigit() for value in fields[4:])
            or not 1 <= int(fields[4]) <= 4096 or int(fields[4]) + int(fields[5]) > 32 << 20):
        raise OSError("auditor returned an invalid receipt")


def publish(binary, tree, checklist, approval, report):
    completed = subprocess.run([binary, tree, checklist, approval], capture_output=True, timeout=30)
    if completed.returncode != 0:
        return completed.returncode if completed.returncode > 0 else 74, completed.stderr

    check_receipt(completed.stdout, approval)
    if not report.name or report.name == "..":
        raise ReportConflict("report needs a filename")
    with ExitStack() as stack:
        root_fd = stack.enter_context(directory(tree))
        out_fd = stack.enter_context(directory(report.parent))
        excluded = identity(os.fstat(root_fd))
        verify_ancestry(out_fd, excluded)
        require_normal_destination(out_fd, report.name, {identity(checklist.stat()), identity(binary.stat())})
        name = ".mizume-tree-audit-" + token_hex(16)
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600, dir_fd=out_fd)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(completed.stdout)
            verify_ancestry(out_fd, excluded)
            require_normal_destination(out_fd, report.name, {identity(checklist.stat()), identity(binary.stat())})
            os.replace(name, report.name, src_dir_fd=out_fd, dst_dir_fd=out_fd)
        except BaseException:
            try:
                os.unlink(name, dir_fd=out_fd)
            except FileNotFoundError:
                pass
            raise
        # The completed replacement is the publication result. Closing directory
        # descriptors after it cannot restore the previous report.
        with suppress(OSError):
            stack.pop_all().close()
    return 0, b""


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("auditor", type=Path)
    parser.add_argument("tree", type=Path)
    parser.add_argument("checklist", type=Path)
    parser.add_argument("approval")
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        status, diagnostic = publish(args.auditor.resolve(), args.tree, args.checklist, args.approval, args.report)
    except ReportConflict as error:
        parser.exit(65, f"{error}\n")
    except (OSError, subprocess.TimeoutExpired) as error:
        parser.exit(74, f"{error}\n")
    sys.stderr.buffer.write(diagnostic)
    raise SystemExit(status)


if __name__ == "__main__":
    main()
