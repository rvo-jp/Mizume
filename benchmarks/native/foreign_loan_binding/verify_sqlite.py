"""Check generated and direct BLOB bindings around a real catalog update."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.native.foreign_loan_binding.sqlite_consumer import fingerprint


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def report(data):
    return b"".join(f"{fingerprint(key, value):016x}\n".encode()
                    for key, value in sorted(data.items()))


def catalog(source):
    return {key.encode():value.encode() for key,value in source.names.items()}


def check(reader, database, mode, wanted, success=True):
    flags = ["--direct"] if mode == "direct" else []
    result = run([reader,*flags,database], env={"PATH":""}, capture_output=True, timeout=20)
    if wanted is None:
        assert result.returncode == 65 and not result.stdout and not result.stderr, result
    else:
        assert result.returncode == 0 and not result.stderr, result
        assert (result.stdout == wanted) == success, (mode,reader.name)
    return result.stdout


def verify(original, reordered, sqlite, original_source, inputs, writer):
    import benchmarks.files
    benchmarks.files.__path__.append(str(original_source/"benchmarks/files"))
    from benchmarks.files.sqlite_live_catalog import verify as fixture
    from benchmarks.files.sqlite_live_catalog.independent_sqlite import Library

    assert (original.parent/"catalog_row.h").read_bytes() == (reordered.parent/"catalog_row.h").read_bytes()
    lib = Library(sqlite)
    with TemporaryDirectory(prefix="mz-loan-") as temporary:
        work = Path(temporary).resolve()
        old, new = fixture.approved_feeds(inputs,work)
        database = work/"catalog.db"
        fixture.init(database,old,lib)
        first_inode = database.stat().st_ino
        outcomes = {}
        for name, snapshot in (("before",old),("after",new)):
            if name=="after":
                fixture.invoke(writer,database,old,new)
                assert database.stat().st_ino == first_inode
            with lib.connect(database,readonly=True) as connection:
                assert fixture.observe(connection) == fixture.expected(snapshot)
            expected = report(catalog(snapshot))
            for mode in ("generated","direct"):
                check(original,database,mode,expected)
            check(reordered,database,"generated",expected)
            failed = check(reordered,database,"direct",expected,success=False)
            assert len(failed) == len(expected)
            disagreed = sum(a!=b for a,b in zip(failed.splitlines(), expected.splitlines(),strict=True))
            outcomes[name] = dict(rows=len(snapshot.names),csv_member_sha256=snapshot.member_sha256,
                                  exact_row_summaries_sha256=sha256(expected).hexdigest(),
                                  stale_positional_call_disagreed=disagreed)

        edge = work/"edge.db"
        with lib.connect(edge,create=True) as connection:
            connection.query("CREATE TABLE stops(stop_id,name)")
            connection.query("INSERT INTO stops VALUES(X'01',X''),(X'610062',X'000AFF')")
        canonical = report({b"\x01":b"",b"a\0b":b"\0\n\xff"})
        check(original,edge,"direct",canonical)
        check(original,edge,"generated",canonical)
        check(reordered,edge,"generated",canonical)
        for value in ("zeroblob(1025)", "NULL", "'not a BLOB'"):
            with lib.connect(edge) as connection:
                connection.query("DELETE FROM stops WHERE stop_id=X'FF'")
                connection.query(f"INSERT INTO stops VALUES(X'FF',{value})")
            for mode in ("generated","direct"):
                check(original,edge,mode,None)
            check(reordered,edge,"generated",None)
    return dict(feeds=outcomes, sqlite_library_sha256=digest(sqlite), sqlite_writer_sha256=digest(writer),
                originals_sha256=digest(original), reordered_sha256=digest(reordered),
                identical_c_prototypes=True, edge_cases=4)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    for argument in ("original","reordered","sqlite","original_source","inputs","writer"):
        p.add_argument(argument,type=lambda path:Path(path).resolve())
    args=p.parse_args()
    print(json.dumps(verify(**vars(args)),indent=2))
