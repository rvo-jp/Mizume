"""Compare pinning the approved ZIP member with pinning its whole archive."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
from shutil import copyfile
from stat import S_ISREG
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from .mbta_import import digest, open_nonblocking
from .prepare_stop_catalog import (
    MEMBER, publish, publish_verified_candidate, require_separate_destination, unpack_member,
)


FIXED = (
    ("0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8",
     "b9ef0d0630a7e7be75224b2ea807f8649717aa7482228a5b549dbb887e3f6c62", 1585612),
    ("10b653ec53ade63049ec8606451edc4a864c2216a8e3f76fc5c59d907909faf2",
     "56527d91bf5a4ce20cc5f1c05f4e6b77cf6f9aa4b95548305bc3c33564d06223", 1585856),
)


class ArchiveBudget(ValueError):
    def __init__(self, read_bytes):
        super().__init__("archive read budget exceeded")
        self.read_bytes = read_bytes


class MeteredArchive:
    def __init__(self, source, budget):
        if budget < 0:
            raise ValueError("the archive read budget must be nonnegative")
        self.source = source
        self.budget = budget
        self.read_bytes = 0
        self.read_calls = 0

    def read(self, n=-1):
        allowance = self.budget - self.read_bytes + 1
        data = self.source.read(allowance if n < 0 else min(n, allowance))
        self.read_calls += 1
        self.read_bytes += len(data)
        if self.read_bytes > self.budget:
            raise ArchiveBudget(self.read_bytes)
        return data

    def seek(self, offset, whence=os.SEEK_SET):
        return self.source.seek(offset, whence)

    def tell(self):
        return self.source.tell()

    def seekable(self):
        return True


def publish_member(archive, approved_member, checker, output, read_budget, member_limit, *, checker_sha256=None):
    require_separate_destination(output, archive, checker)
    with TemporaryDirectory(dir=output.parent) as pending, \
            open(archive, "rb", buffering=0, opener=open_nonblocking) as source:
        if not S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("the archive input must be a regular file")
        archive_view = MeteredArchive(source, read_budget)
        candidate = Path(pending) / MEMBER
        receipt = unpack_member(archive_view, candidate, member_limit)
        if receipt["sha256"] != approved_member:
            raise ValueError("decoded member does not match the approved SHA-256")
        acceptance = publish_verified_candidate(checker, candidate, approved_member, output, checker_sha256)
        return dict(archive_read_bytes=archive_view.read_bytes, archive_read_calls=archive_view.read_calls,
                    **receipt, **acceptance)


def compare(checker, inputs, directory):
    checker_sha256 = digest(checker)
    slot = directory / MEMBER
    results = []
    for (archive_sha, member_sha, limit), archive in zip(FIXED, inputs):
        size = archive.stat().st_size
        full = publish(archive, archive_sha, checker, slot, archive_limit=size, member_limit=limit,
                       checker_sha256=checker_sha256)
        assert full["sha256"] == member_sha and full["bytes"] == limit
        measured = publish_member(archive, member_sha, checker, slot, size, limit,
                                  checker_sha256=checker_sha256)
        reads = measured["archive_read_bytes"]
        assert digest(slot) == member_sha and reads < size
        exact = publish_member(archive, member_sha, checker, slot, reads, limit,
                               checker_sha256=checker_sha256)
        assert exact == measured
        old = b"stop_id,stop_name\nold,Old\n"
        slot.write_bytes(old)
        try:
            publish_member(archive, member_sha, checker, slot, reads - 1, limit,
                           checker_sha256=checker_sha256)
        except ArchiveBudget as error:
            assert error.read_bytes == reads
        else:
            raise ValueError("a tighter byte budget did not reject the member")
        assert slot.read_bytes() == old
        results.append(dict(archive_sha256=archive_sha, archive_bytes=size,
                            tight_budget_preserved_destination=True, **measured))

    archive_sha, member_sha, limit = FIXED[-1]
    old = slot.read_bytes()
    try:
        publish_member(inputs[0], member_sha, checker, slot, inputs[0].stat().st_size, 2_000_000)
    except ValueError as error:
        assert "decoded member does not match" in str(error)
    else:
        raise ValueError("unexpected acceptance of the other edition")
    assert slot.read_bytes() == old

    repacked = directory / "repacked.zip"
    copyfile(inputs[-1], repacked)
    with ZipFile(repacked, "a") as changed:
        extra = ZipInfo("unselected-note.txt", date_time=(2020, 1, 1, 0, 0, 0))
        changed.writestr(extra, b"changed outside the selected member")
    assert digest(repacked) != archive_sha
    try:
        publish(repacked, archive_sha, checker, slot,
                archive_limit=repacked.stat().st_size, member_limit=limit)
    except ValueError as error:
        assert "archive does not match" in str(error)
    else:
        raise ValueError("the archive authority accepted the modified archive")
    assert slot.read_bytes() == old
    repacked_receipt = publish_member(repacked, member_sha, checker, slot, repacked.stat().st_size, limit,
                                      checker_sha256=checker_sha256)
    assert digest(slot) == member_sha
    return dict(checker_sha256=checker_sha256, inputs=results, changed_member_rejected=True,
                changed_zip_sha256=digest(repacked), changed_zip_rejected_by_archive_pin=True,
                changed_zip_selected_member=repacked_receipt)


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("checker", "before", "after"):
        parser.add_argument(name, type=lambda value: Path(value).resolve(strict=True))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-member-pin-") as temporary:
        print(json.dumps(compare(args.checker, [args.before, args.after], Path(temporary)), indent=2))


if __name__ == "__main__":
    main()
