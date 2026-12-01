"""Independently check the inventory against Arrow C++ and DuckDB."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

MAX_SIGNED = (1 << 63) - 1
META_ERROR = b'{"error":"invalid_parquet_metadata"}\n'
OLD_REPORT = b"previous inventory\n"


def digest(file):
    with file.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def ndjson(items):
    return b"".join(json.dumps(item, separators=(",", ":")).encode()+b"\n" for item in items)


def read_independently(decoder, parquet, arrow, files):
    observed = {}
    for source in files:
        version, rows, count, footer = decoder.execute("""
            select format_version,num_rows,num_row_groups,footer_size
            from parquet_file_metadata(?)
        """,[str(source)]).fetchone()
        file_meta = parquet.read_metadata(source)
        assert (rows,count,footer) == (file_meta.num_rows,file_meta.num_row_groups,file_meta.serialized_size)
        # This DuckDB column preserves the Thrift field's presence. In version
        # 1.4.3 the non-NULL value is the presence bit, not the actual byte count.
        compressed_present = dict(decoder.execute("""
            select distinct row_group_id,row_group_compressed_bytes is not null
            from parquet_metadata(?)
        """,[str(source)]).fetchall())
        assert set(compressed_present)==set(range(count))
        completed = run([arrow, source], capture_output=True, check=True, timeout=10)
        assert not completed.stderr
        output = []
        for index, line in enumerate(completed.stdout.splitlines()):
            group, group_rows, uncompressed, compressed = map(int,line.split(b","))
            expected_group = file_meta.row_group(index)
            assert group == index and (group_rows,uncompressed)==(expected_group.num_rows,expected_group.total_byte_size)
            assert compressed_present[group] or compressed==0
            output.append(dict(group=group, rows=group_rows, uncompressed_bytes=uncompressed,
                               compressed_bytes=compressed if compressed_present[group] else None))
        assert len(output)==count
        assert sum(x["rows"] for x in output)==rows
        output.append(dict(version=version,rows=rows,groups=count))
        observed[source] = (output, footer, file_meta.created_by)
    return observed


def execute(binary, source, target, expect, diagnostic=b""):
    target.write_bytes(OLD_REPORT)
    result=run([binary,source,target],capture_output=True,timeout=8)
    assert (result.returncode,result.stdout,result.stderr)==(65 if diagnostic else 0,b"",diagnostic), result
    assert target.read_bytes()==expect, source
    assert not list(target.parent.glob(".mizume-output.*"))
    return sha256(expect).hexdigest()


def varint(number):
    bits = bytearray()
    while number > 127:
        bits.append((number & 127) | 128)
        number >>= 7
    return bytes(bits)+bytes([number])


def field(identifier, kind, data):
    # Use explicit IDs so uncommon backwards jumps are part of the fixtures.
    field_id = 2*identifier if identifier >= 0 else -2*identifier-1
    return bytes([kind])+varint(field_id)+data


def structs(items):
    count = len(items)
    return ((bytes([(count << 4) | 12]) if count < 15 else b"\xfc"+varint(count))
            +b"".join(items))


def group(rows, uncompressed=30, compressed=None):
    data = field(1,9,structs([]))+field(2,6,varint(uncompressed*2))+field(3,6,varint(rows*2))
    if compressed is not None:
        data += field(6,6,varint(compressed*2))
    return data+b"\x00"


def footer(rows, groups, *, version=1):
    return (field(4,9,structs(groups))+field(2,9,structs([b"\x00"]))
            +field(1,5,varint(version*2))+field(3,6,varint(rows*2))+b"\x00")


def wrap(file, data, *, body_bytes=0):
    with file.open("wb") as dest:
        dest.write(b"PAR1")
        if body_bytes:
            dest.seek(body_bytes,1)
        dest.write(data)
        dest.write(len(data).to_bytes(4,"little")+b"PAR1")
    return file


def synthetic_cases(binary, work, target):
    base = footer(5,[group(2,compressed=0),group(3,compressed=14)])
    expected = [dict(group=0,rows=2,uncompressed_bytes=30,compressed_bytes=0),
                dict(group=1,rows=3,uncompressed_bytes=30,compressed_bytes=14),
                dict(version=1,rows=5,groups=2)]
    cases = {}
    fixture = work/"shape.parquet"

    def valid(name, data, rows, **options):
        cases[name] = execute(binary,wrap(fixture,data,**options),target,ndjson(rows))

    def invalid(name, data):
        execute(binary,wrap(fixture,data),target,OLD_REPORT,META_ERROR)
        cases[name] = "rejected"

    valid("zero_compressed_distinct_from_absent",base,expected)
    valid("sparse_4gib_without_data_reads",base,expected,body_bytes=(1 << 32)+17)
    valid("zero_groups",footer(0,[]),[dict(version=1,rows=0,groups=0)])
    valid("exact_int64_max",footer(MAX_SIGNED,[group(MAX_SIGNED,MAX_SIGNED,0)]),[
        dict(group=0,rows=MAX_SIGNED,uncompressed_bytes=MAX_SIGNED,compressed_bytes=0),
        dict(version=1,rows=MAX_SIGNED,groups=1),
    ])
    # Unknown signed field IDs, inline boolean, UUID, and collection booleans.
    unknown = (field(-8,1,b"")+field(-7,13,bytes(range(16)))+field(112,11,b"\x02\x83\x01a\x06\x00\x07")
               +field(113,10,b"\x21\x01\x02")+field(114,12,field(13,7,bytes(8))+b"\x00"))
    valid("unknown_compact_values",base[:-1]+unknown+b"\x00",expected)
    chain = b"\x1c"*29+b"\x00"*30
    valid("nested_unknown_within_limit",base[:-1]+field(111,12,chain)+b"\x00",expected)
    count = 32768
    large = [dict(group=index, rows=0, uncompressed_bytes=0, compressed_bytes=None) for index in range(count)]
    valid("at_group_limit",footer(0,[group(0,0)]*count),[*large,dict(version=1,rows=0,groups=count)])

    for index in range(1,len(base)):
        invalid(f"truncated_{index}",base[:index])
    invalid("over_group_limit",footer(0,[group(0,0)]*(count+1)))
    invalid("nested_unknown_exceeds_limit",
            base[:-1]+field(111,12,b"\x1c"*32+b"\x00"*33)+b"\x00")
    invalid("duplicate_group_field",footer(5,[group(2)[:-1]+field(3,6,b"\x04")+b"\x00",group(3)]))
    invalid("duplicate_root_field",base[:-1]+field(3,6,b"\x0a")+b"\x00")
    invalid("late_mismatched_row_sum",footer(6,[group(2),group(3)]))
    invalid("signed_cumulative_overflow",footer(MAX_SIGNED,[group(MAX_SIGNED),group(1)]))
    negative = field(1,9,structs([]))+field(2,6,b"\x00")+field(3,6,b"\x01")+b"\x00"
    invalid("negative_rows",footer(2,[group(2),negative]))
    invalid("reserved_version",footer(5,[group(2),group(3)],version=3))
    invalid("wrong_type_for_rows",footer(5,[group(2),field(1,9,structs([]))+field(2,6,b"\x00")+field(3,5,b"\x06")+b"\x00"]))
    invalid("unknown_wire_type",base[:-1]+b"\x1e\x00")
    invalid("long_explicit_field_id_overflow",base[:-1]+b"\x01\x80\x80\x04\x00")
    invalid("field_delta_overflows_signed16",base[:-1]+field(32767,1,b"")+b"\x11\x00")
    invalid("varint_continuation_in_tenth_octet",base[:-1]+field(111,6,b"\x80"*10)+b"\x00")
    invalid("int64_zigzag_overflow",base[:-1]+field(111,6,b"\xff"*9+b"\x02")+b"\x00")
    invalid("nonminimal_varint",base[:-1]+field(111,6,b"\x80\x00")+b"\x00")
    invalid("binary_length_exceeds_footer",base[:-1]+field(111,8,varint(20000))+b"\x00")
    invalid("bad_list_boolean_value",base[:-1]+field(111,9,b"\x11\x03")+b"\x00")
    invalid("rejected_plaintext_encryption_field",base[:-1]+field(8,12,b"\x00")+b"\x00")
    invalid("bytes_after_stop",base+b"\x00")
    return cases


def verify(binary, arrow, sources):
    import duckdb
    import pyarrow as pa
    import pyarrow.parquet as parquet

    with TemporaryDirectory(prefix="mz-rowgroups-") as tmp, duckdb.connect() as decoder:
        work = Path(tmp)
        target = work/"inventory"
        generated = work/"nested-17.parquet"
        schema = pa.schema([("row",pa.int32()),("label",pa.list_(pa.string()))],
                           metadata={b"stable-name":b"names"})
        data = pa.Table.from_pydict(dict(row=list(range(17)),label=[["a",None]]*17),schema=schema)
        parquet.write_table(data,generated,row_group_size=1,version="2.6")
        expected = read_independently(decoder,parquet,arrow,[*sources,generated])
        reports={}
        for source,(items,size,creator) in expected.items():
            report = execute(binary,source,target,ndjson(items))
            reports[source.name] = dict(input_sha256=digest(source), input_bytes=source.stat().st_size,
                                        report_sha256=report, summary=items[-1], footer_bytes=size, created_by=creator)
        failures = synthetic_cases(binary,work,target)
    return dict(binary_sha256=digest(binary), oracle_arrow_cpp_sha256=digest(arrow), duckdb=duckdb.__version__,
                pyarrow=pa.__version__, inputs=reports, synthetic_cases=failures)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("binary",type=Path)
    p.add_argument("arrow",type=Path)
    p.add_argument("sources",type=Path,nargs="+")
    args = p.parse_args()
    print(json.dumps(verify(args.binary.resolve(),args.arrow.resolve(),
                            [path.resolve() for path in args.sources]),indent=2))
