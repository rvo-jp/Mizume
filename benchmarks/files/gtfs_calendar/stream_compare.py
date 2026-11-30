"""Compare two complete byte streams under one process deadline."""

import asyncio
from hashlib import sha256
import os
import signal
from tempfile import TemporaryFile


BLOCK_SIZE = 128 * 1024


class Observation:
    def __init__(self):
        self.lines = 0
        self.bytes = 0
        self.hash = sha256()

    def add(self, block):
        self.lines += block.count(b"\n")
        self.bytes += len(block)
        self.hash.update(block)

    def summary(self):
        return {"lines": self.lines, "bytes": self.bytes, "sha256": self.hash.hexdigest()}


async def read_block(stream):
    try:
        return await stream.readexactly(BLOCK_SIZE)
    except asyncio.IncompleteReadError as error:
        return error.partial


async def compare_streams(reference, candidate, *, timeout, scratch):
    commands = (reference, candidate)
    observations = (Observation(), Observation())
    first_difference = None
    first_line = None
    children = []
    finished = False
    with TemporaryFile(dir=scratch) as reference_log, TemporaryFile(dir=scratch) as candidate_log:
        logs = (reference_log, candidate_log)
        try:
            async with asyncio.timeout(timeout):
                for command, log in zip(commands, logs):
                    child = await asyncio.create_subprocess_exec(
                        *command, stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE, stderr=log, start_new_session=True,
                    )
                    children.append(child)
                while True:
                    left, right = await asyncio.gather(*(read_block(child.stdout) for child in children))
                    if not left and not right:
                        break
                    if first_difference is None and left != right:
                        offset = next(
                            (i for i, (a, b) in enumerate(zip(left, right)) if a != b),
                            min(len(left), len(right)),
                        )
                        first_difference = observations[0].bytes + offset + 1
                        first_line = observations[0].lines + left.count(b"\n", 0, offset) + 1
                    observations[0].add(left)
                    observations[1].add(right)
                codes = await asyncio.gather(*(child.wait() for child in children))
                finished = True
        except TimeoutError:
            return {"status": "timed_out", "timeout_seconds": timeout}
        finally:
            if not finished:
                for child in children:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                # A descendant may still hold stdout even if the direct child has exited.
                async with asyncio.timeout(2):
                    await asyncio.gather(*(child.communicate() for child in children))

        failures = []
        for side, code, log in zip(("reference", "candidate"), codes, logs):
            if code:
                log.seek(0)
                failures.append({
                    "side": side, "exit_code": code,
                    "diagnostic": log.read(4096).decode("utf-8", errors="replace").strip(),
                })
        if failures:
            return {"status": "producer_failed", "failures": failures}

    reference_observation, candidate_observation = observations
    if first_difference is not None:
        status = "data_mismatch"
    elif not reference_observation.lines:
        status = "empty_reference"
    else:
        status = "matched"
    return {
        "status": status, "first_differing_byte": first_difference, "first_differing_line": first_line,
        "reference": reference_observation.summary(), "candidate": candidate_observation.summary(),
    }
