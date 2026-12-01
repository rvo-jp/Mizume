"""Share one live Mizume query process among bounded local clients."""

from asyncio import CancelledError, Event, Lock, create_subprocess_exec, start_unix_server, wait_for
from asyncio.subprocess import PIPE
from asyncio import IncompleteReadError, LimitOverrunError
from socket import SOL_SOCKET, SO_SNDBUF
from time import perf_counter

REQUEST_BYTES = 1025
REPLY_BYTES = 4096
INPUT_QUOTA = 16 << 20
OUTPUT_QUOTA = 64 << 20


class StopEngine:
    def __init__(self, executable, stops, *, reply_timeout=5):
        self.program = executable
        self.stops = stops
        self.child = None
        self.reply_timeout = reply_timeout
        self.failed = False
        self._serial = Lock()
        self.received = 0
        self.sent = 0
        self.starts = []
        self.first_queries_ms = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.stop()

    async def start(self):
        self.child = await create_subprocess_exec(
            self.program, self.stops, "-", stdin=PIPE, stdout=PIPE, stderr=PIPE,
            env={"PATH": ""}, limit=REPLY_BYTES,
        )
        self.received = 0
        self.sent = 0
        self.starts.append(self.child.pid)

    async def stop(self):
        child, self.child = self.child, None
        if child is None:
            return
        if self.failed:
            await self.kill(child)
            return
        try:
            _, error = await wait_for(child.communicate(), 5)
            if child.returncode != 0:
                raise ValueError((child.returncode, error.decode(errors="replace")))
        except (CancelledError, TimeoutError):
            await self.kill(child)
            raise

    @staticmethod
    async def kill(child):
        try:
            child.kill()
        except ProcessLookupError:
            pass
        await child.communicate()

    async def query(self, request):
        async with self._serial:
            if self.failed:
                raise ValueError("backend retired after incomplete exchange")
            began = perf_counter()
            try:
                if self.child is not None and (
                    self.received + len(request) > INPUT_QUOTA or self.sent + REPLY_BYTES > OUTPUT_QUOTA
                ):
                    await self.stop()
                new_child = self.child is None
                if new_child:
                    await self.start()
                self.child.stdin.write(request)
                await self.child.stdin.drain()
                reply = await wait_for(self.child.stdout.readuntil(b"\n"), self.reply_timeout)
                if len(reply) > REPLY_BYTES:
                    raise ValueError("unexpected backend response size")
            except (CancelledError, Exception):
                self.failed = True
                await self.stop()
                raise
            self.received += len(request)
            self.sent += len(reply)
            if new_child:
                self.first_queries_ms.append((perf_counter() - began) * 1000)
            return reply


class Broker:
    def __init__(self, engine, *, small_send_buffer=False, connection_limit=2):
        self.engine = engine
        self.connections = 0
        self.accepted = 0
        self.limit = connection_limit
        self.small_send_buffer = small_send_buffer
        self.pressure = Event()
        self.pending_drains = set()
        self.highest_buffer_size = 0
        self.backend_failed = False
        self.idle = Event()
        self.idle.set()

    async def listen(self, address):
        return await start_unix_server(self.client, path=address, limit=REQUEST_BYTES)

    async def client(self, reader, writer):
        if self.connections >= self.limit:
            writer.close()
            await writer.wait_closed()
            return
        self.connections += 1
        self.accepted += 1
        client_id = self.accepted
        self.idle.clear()
        try:
            await self.serve(reader, writer, client_id)
        except (BrokenPipeError, ConnectionResetError, IncompleteReadError, LimitOverrunError):
            pass
        finally:
            self.connections -= 1
            if self.connections == 0:
                self.idle.set()
            writer.close()
            try:
                await writer.wait_closed()
            except (BrokenPipeError, ConnectionResetError):
                pass

    async def serve(self, reader, writer, client_id):
        transport = writer.transport
        if self.small_send_buffer:
            writer.get_extra_info("socket").setsockopt(SOL_SOCKET, SO_SNDBUF, 2048)
            transport.set_write_buffer_limits(high=2048,low=512)
        received = sent = 0
        while not self.backend_failed:
            request = await reader.readuntil(b"\n")
            received += len(request)
            if len(request) > REQUEST_BYTES or received > INPUT_QUOTA:
                return
            try:
                reply = await self.engine.query(request)
            except (IncompleteReadError, LimitOverrunError, TimeoutError, ConnectionError, ValueError):
                self.backend_failed = True
                return
            if len(reply) > REPLY_BYTES:
                self.backend_failed = True
                return
            sent += len(reply)
            if sent > OUTPUT_QUOTA:
                return
            writer.write(reply)
            buffered = transport.get_write_buffer_size()
            self.highest_buffer_size = max(self.highest_buffer_size,buffered)
            drain = client_id, received
            if buffered > transport.get_write_buffer_limits()[1]:
                self.pending_drains.add(drain)
                self.pressure.set()
            try:
                await writer.drain()
            finally:
                self.pending_drains.discard(drain)
