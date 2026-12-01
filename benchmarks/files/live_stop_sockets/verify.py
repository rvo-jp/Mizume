"""Grade a two-client service against an approved immutable stop catalog."""

from argparse import ArgumentParser
from asyncio import Event, create_task, open_unix_connection, gather, run, sleep, wait_for
from contextlib import asynccontextmanager
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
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
        write.transport.abort()
        try:
            await wait_for(write.wait_closed(),3)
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
            a_write.transport.pause_reading()
            a_write.write(request*1400)
            await a_write.drain()
            await wait_for(broker.pressure.wait(),20)
            pending, = broker.pending_drains
            assert pending[0] == 1
            while_a_backpressured=await query(b_read,b_write,short,short_name)
            assert broker.pending_drains == {pending}
            a_write.transport.abort()
            after_a_aborted=await query(b_read,b_write,long,long_name)
        await wait_for(broker.idle.wait(),5)
        async with connection(address) as (a_read,a_write), connection(address) as (b_read,b_write):
            a_write.write(b'\n""\n1,2\n"nonexistent,quoted"\n\xff\n"nonexistent\rquoted"\r\ninvalid\r\r\n')
            await a_write.drain()
            for category in ("invalid","invalid","invalid","missing","invalid","invalid","invalid"):
                expect(await line(a_read),category,"")
            a_write.write(encode_row(short).removesuffix(b"\n")+b"\r\n")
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
        malformed_or_quoted_frames=7,
        a_drain_pending_before_and_after_b_reply=True,
        buffered_while_paused=broker.highest_buffer_size,backend_starts=len(engine.starts),
    )


async def all_stops(address, engine, names):
    broker = Broker(engine)
    server = await broker.listen(address)
    records = sorted(names.items())

    async def share(batch):
        async with connection(address) as (reader, writer):
            for key, name in batch:
                writer.write(encode_row(key))
                await writer.drain()
                expect(await line(reader), "found" if name else "unnamed", name)

    async with server:
        await gather(share(records[::2]), share(records[1::2]))
        await wait_for(broker.idle.wait(), 5)
    assert not broker.backend_failed
    assert len(engine.starts) == 1
    return len(records)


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


async def rejected_late_reply(directory):
    worker = directory / "late-worker"
    first = directory / "first-request"
    release = directory / "allow-reply"
    worker.write_text(f"""#!{sys.executable}
from pathlib import Path
import sys, time
directory = Path(sys.argv[1]).parent
print("ready", flush=True)
assert sys.stdin.readline() == "A\\n"
(directory / "first-request").touch()
while not (directory / "allow-reply").exists():
    time.sleep(0.001)
print("found,A", flush=True)
if sys.stdin.readline() == "B\\n":
    print("found,B", flush=True)
""")
    worker.chmod(0o700)
    async def wait_for_first():
        while not first.exists():
            await sleep(0.001)
    async with StopEngine(worker, directory / "unused", reply_timeout=2) as engine:
        await engine.start()
        assert await wait_for(engine.child.stdout.readline(), 10) == b"ready\n"
        requests = [create_task(engine.query(b"A\n"))]
        try:
            await wait_for(wait_for_first(), 2)
            b_started = Event()

            async def next_request():
                b_started.set()
                return await engine.query(b"B\n")

            requests.append(create_task(next_request()))
            await b_started.wait()
            assert not any(task.done() for task in requests)
            a_result, = await gather(requests[0], return_exceptions=True)
            assert isinstance(a_result, TimeoutError), a_result
            release.touch()
            b_result, = await gather(requests[1], return_exceptions=True)
            assert isinstance(b_result, ValueError) and "retired" in str(b_result), b_result
            assert len(engine.starts) == 1
        finally:
            for task in requests:
                task.cancel()
            await gather(*requests, return_exceptions=True)
    return True


async def verify(executable, stops, *, maximum=False, image=None):
    raw=stops.read_bytes()
    assert sha256(raw).hexdigest()==PIN
    reader=csv.DictReader(io.StringIO(raw.decode("utf-8-sig"),newline=""))
    names={row["stop_id"]:row["stop_name"] for row in reader}
    assert len(names)==10332
    long=max(names,key=lambda name:len(names[name].encode()))
    short=min(names)
    if image is not None:
        from benchmarks.files.live_stop_sockets.image_engine import IMAGE_SHA256, ImageEngine
    with TemporaryDirectory(prefix="mz-sockets-") as temporary:
        directory = Path(temporary)
        address = directory / "app.sock"
        snapshot = directory / "stops.txt"
        snapshot.write_bytes(raw)
        if image is not None:
            engine_for = lambda: ImageEngine(executable,image)
        else:
            engine_for = lambda: StopEngine(executable,snapshot)
        late_reply_rejected = await rejected_late_reply(directory) if image is None else None
        async with engine_for() as engine:
            first=await two_clients(address,engine,short,long,names[short],names[long])
            first["first_query_ms"]=engine.first_queries_ms
            if image is not None:
                first["load_validate_ms"]=engine.validate_ms
        async with engine_for() as engine:
            checked = await all_stops(address.with_name("all.sock"), engine, names)
        if maximum:
            address = address.with_name("max.sock")
            async with engine_for() as engine:
                largest=await exhausted_session(address,engine)
                largest["first_queries_ms"]=engine.first_queries_ms
                assert len(engine.starts)==(1 if image is not None else 2)
            if image is None:
                frame=b"z"*(REQUEST_BYTES-1)+b"\n"
                direct=subprocess.run([executable,snapshot,"-"],input=frame*16384,capture_output=True,
                                      timeout=30,env={"PATH":""})
                assert direct.returncode == 65,direct
                assert 0<len(direct.stdout.splitlines())<16384
                largest["single_child_exit"]=direct.returncode
                largest["single_child_responses"]=len(direct.stdout.splitlines())
        else:
            largest=None
    return dict(
        stops_sha256=PIN,executable_sha256=sha256(executable.read_bytes()).hexdigest(),
        reference_image_sha256=IMAGE_SHA256 if image is not None else None,
        late_reply_rejected=late_reply_rejected, catalog_rows_compared=checked,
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
