"""Grade a two-client service against an approved immutable stop catalog."""

from argparse import ArgumentParser
from asyncio import open_unix_connection, gather, run, wait_for
from contextlib import asynccontextmanager
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.files.live_stop_sockets.broker import Broker, StopEngine, INPUT_QUOTA, REQUEST_BYTES

PIN = "56527d91bf5a4ce20cc5f1c05f4e6b77cf6f9aa4b95548305bc3c33564d06223"


@asynccontextmanager
async def connection(address, *, limit=4096):
    read,write = await open_unix_connection(address,limit=limit)
    try:
        yield read,write
    finally:
        write.close()
        try:
            await write.wait_closed()
        except (BrokenPipeError,ConnectionResetError):
            pass


def encode_row(*fields):
    stream = io.StringIO(newline="")
    csv.writer(stream,lineterminator="\n").writerow(fields)
    return stream.getvalue().encode()


def expect(raw,*fields):
    assert list(csv.reader(io.StringIO(raw.decode()))) == [list(fields)],raw


async def line(reader):
    return await wait_for(reader.readline(),5)


async def query(reader,writer,key,name):
    began=perf_counter()
    writer.write(encode_row(key))
    await writer.drain()
    expect(await line(reader),"found",name)
    return (perf_counter()-began)*1000


async def two_clients(address, engine, short, long, short_name, long_name):
    broker=Broker(engine,small_send_buffer=True)
    server=await broker.listen(address)
    async with server:
        async with connection(address,limit=128) as (a_read,a_write), connection(address) as (b_read,b_write):
            request=encode_row(long)
            cut=len(request)//2
            a_write.write(request[:cut])
            await a_write.drain()
            while_a_incomplete=await query(b_read,b_write,short,short_name)
            a_write.write(request[cut:]+encode_row(short))
            await a_write.drain()
            expect(await line(a_read),"found",long_name)
            expect(await line(a_read),"found",short_name)
            a_write.write(request*1400)
            await a_write.drain()
            await wait_for(broker.pressure.wait(),20)
            assert broker.pending_drains == {1}
            while_a_backpressured=await query(b_read,b_write,short,short_name)
            assert broker.pending_drains == {1}
            a_write.transport.abort()
            after_a_aborted=await query(b_read,b_write,long,long_name)
        await wait_for(broker.idle.wait(),5)
        async with connection(address) as (a_read,a_write), connection(address) as (b_read,b_write):
            a_write.write(b'\n""\n1,2\n"nonexistent,quoted"\n\xff\n')
            await a_write.drain()
            for category in ("invalid","invalid","invalid","missing","invalid"):
                expect(await line(a_read),category,"")
            a_write.write(encode_row(short))
            a_write.write_eof()
            expect(await line(a_read),"found",short_name)
            assert not await line(a_read)
            after_half_close=await query(b_read,b_write,long,long_name)
        await wait_for(broker.idle.wait(),5)
        async with connection(address) as (a_read,a_write), connection(address) as (b_read,b_write):
            a_write.write(b"z"*REQUEST_BYTES+b"\n")
            await a_write.drain()
            assert not await line(a_read)
            after_oversize=await query(b_read,b_write,long,long_name)
        await wait_for(broker.idle.wait(),5)
    assert not broker.backend_failed
    assert len(engine.starts)==1
    return dict(
        independent_queries_ms=[while_a_incomplete,while_a_backpressured,after_a_aborted,after_half_close,after_oversize],
        malformed_or_quoted_frames=5,
        a_drain_pending_before_and_after_b_reply=True,
        buffered_while_paused=broker.highest_buffer_size,backend_starts=len(engine.starts),
    )


async def exhausted_session(address,engine):
    broker=Broker(engine)
    server=await broker.listen(address)
    count=8192
    frame=b"z"*(REQUEST_BYTES-1)+b"\n"
    assert count*len(frame)<INPUT_QUOTA<count*2*len(frame)
    async def bulk():
        async with connection(address) as (reader,writer):
            measured=[]
            for _ in range(count):
                begin=perf_counter()
                writer.write(frame)
                await writer.drain()
                result=await line(reader)
                expect(result,"missing","")
                measured.append((perf_counter()-begin)*1000)
            return measured
    async with server:
        a,b=await gather(bulk(),bulk())
        await wait_for(broker.idle.wait(),5)
    assert not broker.backend_failed
    stats=sorted(a+b)
    return dict(
        served_requests=len(stats),bytes_received=count*2*len(frame),
        backend_starts=len(engine.starts),median_ms=median(stats),
        maximum_ms=max(stats),p99_ms=stats[int(len(stats)*0.99)],
    )


async def verify(executable, stops, *, maximum=False, image=None):
    raw=stops.read_bytes()
    assert sha256(raw).hexdigest()==PIN
    reader=csv.DictReader(io.StringIO(raw.decode("utf-8-sig"),newline=""))
    names={row["stop_id"]:row["stop_name"] for row in reader}
    assert len(names)==10332
    long=max(names,key=lambda name:len(names[name].encode()))
    short=min(names)
    if image is not None:
        from benchmarks.files.live_stop_sockets.image_engine import ImageEngine
        engine_for = lambda: ImageEngine(executable,image)
    else:
        engine_for = lambda: StopEngine(executable,stops)
    with TemporaryDirectory(prefix="mz-sockets-") as temporary:
        address=Path(temporary) / "app.sock"
        async with engine_for() as engine:
            first=await two_clients(address,engine,short,long,names[short],names[long])
            first["first_query_ms"]=engine.first_queries_ms
            if image is not None:
                first["load_validate_ms"]=engine.validate_ms
        if maximum:
            address = address.with_name("max.sock")
            async with engine_for() as engine:
                largest=await exhausted_session(address,engine)
                largest["first_queries_ms"]=engine.first_queries_ms
                assert len(engine.starts)==(1 if image is not None else 2)
            if image is None:
                frame=b"z"*(REQUEST_BYTES-1)+b"\n"
                direct=subprocess.run([executable,stops,"-"],input=frame*16384,capture_output=True,
                                      timeout=30,env={"PATH":""})
                assert direct.returncode == 65,direct
                assert 0<len(direct.stdout.splitlines())<16384
                largest["single_child_exit"]=direct.returncode
                largest["single_child_responses"]=len(direct.stdout.splitlines())
        else:
            largest=None
    return dict(
        stops_sha256=PIN,executable_sha256=sha256(executable.read_bytes()).hexdigest(),
        reference_image_sha256=sha256(image.read_bytes()).hexdigest() if image is not None else None,
        output_at_actual_backpressure=first,lifetime_over_one_child_quota=largest,
    )


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    resolve=lambda path:Path(path).resolve()
    parser.add_argument("query",type=resolve)
    parser.add_argument("stops",type=resolve)
    parser.add_argument("--maximum",action="store_true")
    parser.add_argument("--image",type=resolve,help="Treat the first argument as a catalog library.")
    args=parser.parse_args()
    print(json.dumps(run(verify(args.query,args.stops,maximum=args.maximum,image=args.image)),indent=2))
