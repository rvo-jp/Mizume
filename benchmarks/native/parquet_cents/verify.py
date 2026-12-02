"""Independently verify exact cents, wide totals, and failure-safe publication."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from benchmarks.native.arrow_borrowed_window.verify import PARQUET_SHA256
from benchmarks.native.parquet_cents.numeric import cents_from_float
from benchmarks.native.parquet_cents.verify_numeric import verify_converter, verify_offsets
from benchmarks.native.parquet_zone_count.verify import (
    check_loaded, corrupt_page, fail, invoke, limit_output, measure, sha,
)

from benchmarks.native.parquet_cents.report import HEADER


def expected(connection, source):
    sql = "select PULocationID, total_amount from read_parquet(?)"
    query = connection.execute(sql, [str(source)])
    groups = {}
    total_rows = negative_rows = 0
    while records := query.fetchmany(65536):
        for zone,value in records:
            assert zone is None or 1 <= zone <= 265
            entry = groups.setdefault(zone,[0,0,0])
            entry[0] += 1
            if value is not None:
                entry[1] += 1
                entry[2] += cents_from_float(value)
                negative_rows += value < 0
            total_rows += 1
    rows = sorted(groups,key=lambda zone:(zone is None,zone or 0))
    data = HEADER + b"".join(f"{'NULL' if zone is None else zone},{a},{b},{c}\n".encode()
                             for zone in rows for a,b,c in (groups[zone],))
    return data,total_rows,negative_rows,len(rows),sum(group[2] for group in groups.values())


def fixture(path, values):
    zone, total = zip(*values,strict=True) if values else ((),())
    table = pa.table({"PULocationID":pa.array(zone,type=pa.int32()),
                      "total_amount":pa.array(total,type=pa.float64())})
    pq.write_table(table,path,row_group_size=4,use_dictionary=False,compression=None,write_page_checksum=True)
    return path


def checked(client, source, target, csv, *, batch=None, reference=False):
    result=invoke(client,source,target,batch=batch,reference=reference)
    assert result.returncode == 0 and not result.stdout and not result.stderr,result
    assert target.read_bytes() == csv
    assert not list(target.parent.glob(".mizume-zones-*"))


def check_cases(client, decoder, work, real):
    target=work/"case.csv"
    records=[(1,0.125),(1,-0.375),(2,2.675),(2,-0.015),(2,None),(None,0.375),(None,None),(265,-0.0)]
    zeros=fixture(work/"empty.parquet",[])
    checked(client,zeros,target,HEADER)
    rows=fixture(work/"rows.parquet",records)
    oracle,b,c,d,e=expected(decoder,rows)
    assert oracle == HEADER+b"1,2,2,-26\n2,3,2,266\n265,1,1,0\nNULL,2,1,38\n"
    for flag in (False,True):
        for step in (1,3,65536):
            checked(client,rows,target,oracle,batch=step,reference=flag)

    amount=float(1<<56)
    values=[(1,amount)]*3+[(2,-amount)]*3+[(3,amount),(3,amount),(3,-amount),(3,-amount),(3,0.125)]
    wide=fixture(work/"wide.parquet",values)
    reordered=fixture(work/"wide-reordered.parquet",list(reversed(values)))
    big=HEADER+b"1,3,3,21617278211378380800\n2,3,3,-21617278211378380800\n3,5,5,12\n"
    assert expected(decoder,wide)[0]==big and expected(decoder,reordered)[0]==big
    for flag in (False,True):
        checked(client,wide,target,big,batch=4,reference=flag)
        checked(client,reordered,target,big,batch=3,reference=flag)

    good=[(1,1.0)]*8
    errors={}
    for name, bad in (("nan",float("nan")),("infinity",float("inf")),("negative_infinity",-float("inf")),
                      ("signed64_amount_overflow",1e30)):
        bad_input=fixture(work/(name+".parquet"),good+[(1,bad)])
        errors[name]=fail(client,bad_input,target,65,b"signed cents at row 9",batch=4)
    bad_zone=fixture(work/"zone.parquet",good+[(266,1.0)])
    errors["bad_zone_late"]=fail(client,bad_zone,target,65,b"at row 9",batch=4)
    bad_page=fixture(work/"crc.parquet",good+[(1,3.5)])
    corrupt_page(bad_page,column=1,row_group=2)
    errors["corrupt_selected_amount_after_eight_rows"]=fail(client,bad_page,target,65,b"after 8 rows",batch=4)
    assert "CRC" in errors["corrupt_selected_amount_after_eight_rows"]
    errors["staging_write_fails"]=fail(client,real,target,74,b"write report",preexec_fn=limit_output)
    return dict(verified_empty_nullable_batch_and_wide_cases=True,read_rejections=errors)


def verify(client, library, input, rounds):
    assert sha(input)==PARQUET_SHA256
    with TemporaryDirectory(prefix="mz-cents-") as folder, duckdb.connect(config={"threads":1}) as decoder:
        work=Path(folder)
        csv,rows,negative,zones,total=expected(decoder,input)
        assert rows==3475226 and negative==63037 and zones==261
        bindings=check_loaded(client,library,input,work/"linked.csv",csv)
        checks=check_cases(client,decoder,work,input)
        elapsed=measure(client,input,work,csv,rounds)
    return dict(input_sha256=PARQUET_SHA256,client_sha256=sha(client),linked_libraries=bindings,
                report_sha256=sha256(csv).hexdigest(),report_bytes=len(csv),rows=rows,negative_rows=negative,
                zones=zones,grand_total_cents=total,rounding_patterns=verify_converter(library),
                independent_decoder=f"DuckDB {duckdb.__version__} and Python integer ratios",
                distinct_nonzero_validity_offsets=verify_offsets(library),
                **checks,**elapsed)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    for parameter in ("client","library","input"):
        p.add_argument(parameter,type=lambda value:Path(value).resolve())
    p.add_argument("--rounds",type=int,default=11)
    args=p.parse_args()
    if args.rounds<1:
        p.error("--rounds must be positive")
    print(json.dumps(verify(**vars(args)),ensure_ascii=False,indent=2))
