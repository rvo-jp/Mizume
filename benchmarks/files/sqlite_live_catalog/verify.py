"""Compare a native catalog update with pinned SQLite and the two approved feeds."""

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import csv
import io
import json
import os
import select
import signal
import subprocess
from zipfile import ZipFile

from benchmarks.files.sqlite_live_catalog import contract
from benchmarks.files.sqlite_live_catalog.independent_sqlite import Library, SqlError
from benchmarks.support import ROOT

FIRST_REQUEST = "1" * 64
SECOND_REQUEST = "2" * 64
OTHER_REQUEST = "3" * 64


@dataclass(frozen=True)
class Document:
    file: Path
    revision: str
    archive_sha256: str
    member_sha256: str
    raw: bytes
    names: dict[str, str]

    @property
    def metadata(self):
        return (self.revision, self.archive_sha256, self.member_sha256)


def digest(data):
    return sha256(data).hexdigest()


def from_feed(source, destination, approved):
    archive_hash = digest(source.read_bytes())
    assert archive_hash == approved["archive_sha256"]
    with ZipFile(source) as archive:
        assert archive.namelist().count("stops.txt") == 1
        data = archive.read("stops.txt")
    member_hash = digest(data)
    assert member_hash == approved["sha256"]
    lines = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    names = {}
    for row in lines:
        assert row["stop_id"] not in names
        names[row["stop_id"]] = row["stop_name"]
    payload = dict(archive_sha256=archive_hash, member_sha256=member_hash, stops=sorted(names.items()))
    raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    assert len(raw) <= contract.MAX_DOCUMENT
    destination.write_bytes(raw)
    return Document(destination, digest(raw), archive_hash, member_hash, raw, names)


def approved_feeds(source, work):
    evidence = ROOT / "docs/measurements/gtfs/interactive-line-output/bounded-archive-publication.json"
    profiles = json.loads(evidence.read_text())["environments"]["macos_arm64"]
    yield from (from_feed(source / (date + ".zip"), work / (date + ".json"), profiles[role])
                for date, role in (("20250521", "previous"), ("20261120", "next")))


def blob(raw):
    return "X'" + raw.hex() + "'"


def sql_text(raw):
    return "CAST(" + blob(raw) + " AS TEXT)"


def observe(connection):
    metadata, = connection.query("SELECT revision,archive_sha256,member_sha256 FROM catalog_meta")
    rows = connection.query("SELECT hex(stop_id),hex(name) FROM stops ORDER BY stop_id")
    return metadata, {bytes.fromhex(key).decode(): bytes.fromhex(value).decode() for key, value in rows}


def receipts(connection):
    return connection.query(
        "SELECT request_id,expected_revision,applied_revision FROM catalog_receipts ORDER BY request_id"
    )


def expected(side):
    return side.metadata, side.names


def init(database, fixture, library, *, utf16=False, with_receipts=True):
    keys = ",".join(f"({blob(key.encode())},{blob(value.encode())})" for key,value in fixture.names.items())
    assert all(len(field) == 64 and set(field) <= set("0123456789abcdef") for field in fixture.metadata)
    metadata = ",".join(f"'{field}'" for field in fixture.metadata)
    with library.connect(database, create=True) as client:
        if utf16:
            client.query("PRAGMA encoding='UTF-16le'")
        assert client.query("PRAGMA journal_mode=WAL") == [("wal",)]
        client.query(contract.FORMAT)
        if with_receipts:
            client.query(contract.RECEIPT_SCHEMA)
        client.query("BEGIN IMMEDIATE")
        client.query("INSERT INTO catalog_meta VALUES(1," + metadata + ")")
        client.query("INSERT INTO stops VALUES " + keys)
        client.query("COMMIT")
        assert observe(client) == expected(fixture)


def command(binary, db, current, new, document=None, *, request_id=FIRST_REQUEST):
    return [binary, db, request_id, current.revision, new.revision, new.file if document is None else document]


def invoke(binary, db, current, new, *, expected_code=0, diagnostic=None, document=None,
           request_id=FIRST_REQUEST):
    reply = subprocess.run(command(binary, db, current, new, document, request_id=request_id), cwd=db.parent,
                           env={"PATH": ""}, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    assert reply.returncode == expected_code, reply
    if diagnostic:
        assert reply.stdout == b"" and json.loads(reply.stderr) == {"error": diagnostic}, reply
    else:
        assert (reply.stdout,reply.stderr) == (b"applied\n",b""), reply


def compare_sqlite(client, before, after, request_id=FIRST_REQUEST):
    client.query("PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON")
    client.query("BEGIN IMMEDIATE")
    token = sql_text(request_id.encode())
    prior = client.query(f"SELECT expected_revision,applied_revision FROM catalog_receipts WHERE request_id={token}")
    if prior:
        client.query("ROLLBACK")
        return "applied" if prior == [(before.revision, after.revision)] else "request_conflict"
    if client.query("SELECT revision FROM catalog_meta") != [(before.revision,)]:
        client.query("ROLLBACK")
        return "stale"
    assert client.query(contract.VERIFY_GENERATION.replace("?1",sql_text(before.revision.encode()))) == [("1",)]
    doc = sql_text(after.raw)
    assert client.query(contract.VERIFY_DOCUMENT.replace("?1",doc)) == [("1",)]
    client.query(contract.REMOVE_OLD)
    client.query(contract.INSERT_ROWS.replace("?1",doc))
    client.query(contract.UPDATE_GENERATION.replace("?1",sql_text(after.revision.encode())).replace("?2",doc))
    client.query(f"INSERT INTO catalog_receipts VALUES({token},{sql_text(before.revision.encode())},"
                 f"{sql_text(after.revision.encode())})")
    assert client.query(contract.VERIFY_STAGED.replace("?1",sql_text(after.revision.encode()))
                        .replace("?2",doc)) == [("1",)]
    client.query("COMMIT")
    return "applied"


def staged_fault(document, folder):
    faulty = json.loads(document.raw)
    faulty["stops"].append(faulty["stops"][0])
    new = folder / "duplicate-late.json"
    raw = json.dumps(faulty,ensure_ascii=False).encode()
    new.write_bytes(raw)
    return Document(new,digest(raw),document.archive_sha256,document.member_sha256,raw,document.names)


def faulty_provenance(document, folder):
    shape = json.loads(document.raw)
    shape["member_sha256"] += "\0unexpected"
    path = folder / "invalid-provenance.json"
    raw = json.dumps(shape,ensure_ascii=False).encode()
    path.write_bytes(raw)
    return Document(path,digest(raw),document.archive_sha256,document.member_sha256,raw,document.names)


def expected_state(library, db, side, ledger=None):
    with library.connect(db,readonly=True) as downstream:
        downstream.query("BEGIN")
        assert observe(downstream) == expected(side)
        if ledger is not None:
            assert receipts(downstream) == ledger
        assert downstream.query("PRAGMA quick_check") == [("ok",)]


def verify_recovery(binary, library, folder, old, new):
    db = folder / "lost acknowledgement.db"
    init(db,old,library,with_receipts=False)
    first = (FIRST_REQUEST,old.revision,new.revision)
    second = (SECOND_REQUEST,new.revision,old.revision)
    with library.connect(db,readonly=True) as previous_schema:
        previous_schema.query("BEGIN")
        assert observe(previous_schema) == expected(old)
        invoke(binary,db,old,new,expected_code=74,diagnostic="catalog_io")
        with library.connect(db) as writer:
            writer.query(contract.RECEIPT_SCHEMA)
        assert observe(previous_schema) == expected(old)
        expected_state(library,db,old,[])
    with library.connect(db,readonly=True) as reader:
        reader.query("BEGIN")
        assert observe(reader) == expected(old) and receipts(reader) == []
        read_end, write_end = os.pipe()
        os.close(read_end)
        with os.fdopen(write_end,"wb") as closed:
            lost = subprocess.run(command(binary,db,old,new),stdout=closed,stderr=subprocess.PIPE,timeout=30)
        assert lost.returncode == -signal.SIGPIPE and lost.stderr == b"", lost
        expected_state(library,db,new,[first])
        assert observe(reader) == expected(old) and receipts(reader) == []
        reader.query("COMMIT")

    invoke(binary,db,old,new)
    expected_state(library,db,new,[first])
    invoke(binary,db,new,old,request_id=SECOND_REQUEST)
    expected_state(library,db,old,[first,second])
    with library.connect(db) as client:
        client.query("""
          CREATE TRIGGER forbid_replay_delete BEFORE DELETE ON stops
          BEGIN SELECT RAISE(ABORT,'replay modified stops'); END;
          CREATE TRIGGER forbid_replay_revision BEFORE UPDATE ON catalog_meta
          BEGIN SELECT RAISE(ABORT,'replay modified the revision'); END;
          CREATE TRIGGER forbid_replay_receipt BEFORE INSERT ON catalog_receipts
          BEGIN SELECT RAISE(ABORT,'replay inserted a receipt'); END;
        """)
    invoke(binary,db,old,new)
    expected_state(library,db,old,[first,second])
    invoke(binary,db,old,new,document=old.file,expected_code=65,diagnostic="invalid_catalog")
    invoke(binary,db,new,new,expected_code=76,diagnostic="catalog_request_conflict")
    invoke(binary,db,old,old,expected_code=76,diagnostic="catalog_request_conflict")
    invoke(binary,db,new,old,request_id=OTHER_REQUEST,expected_code=73,diagnostic="stale_catalog_revision")
    expected_state(library,db,old,[first,second])

    control = folder / "sqlite receipt control.db"
    init(control,old,library)
    with library.connect(control) as client:
        assert compare_sqlite(client,old,new) == "applied"
        assert compare_sqlite(client,new,old,SECOND_REQUEST) == "applied"
        assert compare_sqlite(client,old,new) == "applied"
        assert compare_sqlite(client,new,new) == "request_conflict"
        assert compare_sqlite(client,old,old) == "request_conflict"
        assert compare_sqlite(client,new,old,OTHER_REQUEST) == "stale"
    expected_state(library,control,old,[first,second])

    ignored = folder / "ignored receipt.db"
    init(ignored,old,library)
    with library.connect(ignored) as client:
        client.query("CREATE TRIGGER ignore_receipt BEFORE INSERT ON catalog_receipts "
                     "BEGIN SELECT RAISE(IGNORE); END")
    invoke(binary,ignored,old,new,expected_code=74,diagnostic="catalog_io")
    expected_state(library,ignored,old,[])

    return dict(lost_response_exit=lost.returncode, replay_after_intervening_update=True,
                migrated_existing_reader=True, replay_without_sql_changes=True,
                replay_requires_original_approved_document=True,
                receipts_retained=2, conflicting_request_exit=76, new_stale_request_exit=73,
                ignored_receipt_rolled_back=True, same_sqlite_control_state=True)


def verify(binary, approved_sqlite, feeds, crash_checkpoint=None):
    library = Library(approved_sqlite)
    with TemporaryDirectory(prefix="mizume-live-catalog-") as directory:
        work = Path(directory).resolve()
        old,new = approved_feeds(feeds,work)
        db = work / "current catalog.db"
        init(db,old,library)
        invalid = staged_fault(new,work)

        invoke(binary,db,old,new,expected_code=65,diagnostic="invalid_catalog",document=old.file)
        expected_state(library,db,old)
        invoke(binary,db,old,invalid,expected_code=65,diagnostic="invalid_catalog")
        expected_state(library,db,old)
        invoke(binary,db,old,faulty_provenance(new,work),expected_code=65,diagnostic="invalid_catalog")
        expected_state(library,db,old)
        with library.connect(db) as writer:
            writer.query("BEGIN IMMEDIATE")
            invoke(binary,db,old,new,expected_code=75,diagnostic="catalog_busy")
            writer.query("ROLLBACK")
        expected_state(library,db,old)

        if crash_checkpoint is not None:
            with subprocess.Popen(command(crash_checkpoint,db,old,new), cwd=work, env={"PATH":""},
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                try:
                    ready, _, _ = select.select([process.stdout], [], [], 20)
                    assert ready and process.stdout.readline() == b"ready-to-commit\n"
                    staged_bytes=Path(str(db)+"-wal").stat().st_size
                    assert staged_bytes > 32
                    expected_state(library,db,old,[])
                    invoke(binary,db,old,new,expected_code=75,diagnostic="catalog_busy")
                finally:
                    process.kill()
                    assert process.wait(timeout=10) == -signal.SIGKILL
            expected_state(library,db,old,[])
        else:
            staged_bytes = None

        with library.connect(db,readonly=True) as previous:
            previous.query("BEGIN")
            assert observe(previous) == expected(old)
            same_inode=db.stat().st_ino
            invoke(binary,db,old,new)
            assert db.stat().st_ino == same_inode
            assert observe(previous) == expected(old)
            expected_state(library,db,new)
            previous.query("COMMIT")
            assert observe(previous) == expected(new)
        invoke(binary,db,old,new,request_id=OTHER_REQUEST,expected_code=73,diagnostic="stale_catalog_revision")
        invoke(binary,db,old,faulty_provenance(new,work),request_id=OTHER_REQUEST,
               expected_code=65,diagnostic="invalid_catalog")
        expected_state(library,db,new)

        control = work / "ordinary sqlite.db"
        init(control,old,library)
        with library.connect(control,readonly=True) as previous:
            previous.query("BEGIN")
            assert observe(previous) == expected(old)
            with library.connect(control) as client:
                compare_sqlite(client,old,new)
            assert observe(previous) == expected(old)
            expected_state(library,control,new)
            previous.query("COMMIT")

        added=new.names.keys() - old.names.keys()
        removed=old.names.keys() - new.names.keys()
        renamed={key for key in new.names.keys() & old.names.keys() if new.names[key] != old.names[key]}
        assert (len(old.names),len(new.names),len(added),len(removed),len(renamed)) == (10323,10332,216,207,454)
        constrained = work / "dependent rows.db"
        init(constrained,old,library)
        protected = min(removed)
        with library.connect(constrained) as client:
            client.query("PRAGMA foreign_keys=ON")
            client.query("CREATE TABLE trips(origin BLOB NOT NULL REFERENCES stops(stop_id) "
                         "DEFERRABLE INITIALLY DEFERRED)")
            client.query("INSERT INTO trips VALUES(" + blob(protected.encode()) + ")")
            try:
                compare_sqlite(client,old,new)
                raise AssertionError("the deferred constraint did not reject COMMIT")
            except SqlError as error:
                assert error.status == 19, error
                # The staged revision is visible to the failed writer until rollback.
                assert observe(client) == expected(new)
                client.query("ROLLBACK")
        invoke(binary,constrained,old,new,expected_code=74,diagnostic="catalog_io")
        expected_state(library,constrained,old)
        ignored = work / "ignored meta.db"
        init(ignored,old,library)
        with library.connect(ignored) as client:
            client.query("CREATE TRIGGER ignore_revision BEFORE UPDATE ON catalog_meta "
                         "BEGIN SELECT RAISE(IGNORE); END")
        invoke(binary,ignored,old,new,expected_code=74,diagnostic="catalog_io")
        expected_state(library,ignored,old)
        unsupported = work / "utf16.db"
        init(unsupported,old,library,utf16=True)
        invoke(binary,unsupported,old,new,expected_code=74,diagnostic="catalog_io")
        expected_state(library,unsupported,old)
        return dict(
            binary_sha256=digest(binary.read_bytes()),
            sqlite_sha256=digest(approved_sqlite.read_bytes()),
            rows=[len(old.names),len(new.names)],
            document_sha256=[old.revision,new.revision],
            archive_and_member=[side.metadata[1:] for side in (old,new)],
            changes={"add":len(added),"remove":len(removed),"rename":len(renamed)},
            recovery=verify_recovery(binary,library,work,old,new),
            checks=["unapproved_document","late_duplicate","busy_writer","same_inode",
                    "old_reader_snapshot","new_reader_snapshot","stale_writer","direct_sql_control",
                    "deferred_constraint_rejects_commit","staged_metadata_disagrees",
                    "embedded_nul_in_provenance","unsupported_database_encoding"],
            crash_after_cacheflush={
                "binary_sha256":digest(crash_checkpoint.read_bytes()) if crash_checkpoint is not None else None,
                "wal_file_bytes":staged_bytes,"previous_view_restored":staged_bytes is not None,
            },
        )


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    resolve = lambda value: Path(value).resolve()
    parser.add_argument("binary", type=resolve)
    parser.add_argument("sqlite_library", type=resolve)
    parser.add_argument("feeds", type=resolve)
    parser.add_argument("--crash-checkpoint", type=resolve)
    args=parser.parse_args()
    print(json.dumps(verify(args.binary,args.sqlite_library,args.feeds,args.crash_checkpoint),indent=2))
