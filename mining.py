"""The SHA-256 search, and the separate processes that let it use several cores.

Kept apart from the wallet on purpose: a mining process only ever receives a block
header to work on. It never sees the wallet, a password or a key.
"""
import hashlib
import multiprocessing
import os
import secrets
import signal
import struct
import time
from multiprocessing.connection import wait

CHUNK = 20_000          # nonces tried between checks for new instructions


def available_cores():
    try:
        count = len(os.sched_getaffinity(0))
    except AttributeError:
        count = os.cpu_count() or 1
    return max(1, min(count, 60))       # Windows can't wait on more than 63 processes


def search_nonces(prefix, target, start, count):
    """Try nonces until the double SHA-256 is at or below the target."""
    base = hashlib.sha256(prefix)
    sha256, pack, goal = hashlib.sha256, struct.Struct(">Q").pack, target.to_bytes(32, "big")
    for nonce in range(start, start + count):
        attempt = base.copy()
        attempt.update(pack(nonce))
        if sha256(attempt.digest()).digest() <= goal:
            return nonce
    return None


def be_polite():
    """Run below normal priority, so the computer stays responsive."""
    try:
        if os.name == "nt":
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.GetCurrentProcess.restype = ctypes.c_void_p
            kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x4000)
        else:
            os.nice(10)
    except (OSError, AttributeError):
        pass


def worker(pipe):
    """One mining process. It stops by itself if the wallet closes or crashes."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    be_polite()
    job, hashes, reported = None, 0, time.monotonic()
    try:
        while True:
            if job is None or pipe.poll():
                job = pipe.recv()
                continue
            number, prefix, target, nonce = job
            found = search_nonces(prefix, target, nonce, CHUNK)
            hashes += CHUNK if found is None else found - nonce + 1
            job = None if found is not None else (number, prefix, target, nonce + CHUNK)
            now = time.monotonic()
            if found is not None or now - reported >= 0.5:
                pipe.send((number, found, hashes))
                hashes, reported = 0, now
    except (EOFError, OSError):
        pass


class Crew:
    """Starts, stops and instructs the mining processes. Used from one thread only."""

    def __init__(self):
        self.members = []               # (process, our end of its pipe)
        self.number = 0
        self.started = time.monotonic()
        self.history = []               # (time, hashes) for the last few seconds

    def resize(self, count):
        # "spawn" gives each process a clean start and works the same on every system.
        context = multiprocessing.get_context("spawn")
        if count != len(self.members):
            self.history, self.started = [], time.monotonic()
        while len(self.members) > count:
            self._dismiss(self.members.pop())
        while len(self.members) < count:
            ours, theirs = context.Pipe()
            process = context.Process(target=worker, args=(theirs,), daemon=True)
            try:
                process.start()
            except BaseException:
                ours.close()
                raise
            finally:
                theirs.close()
            self.members.append((process, ours))

    @staticmethod
    def _dismiss(member):
        process, pipe = member
        pipe.close()                    # the worker sees this and exits
        process.join(2)
        if process.is_alive():
            process.terminate()
            process.join(2)

    def assign(self, prefix, target):
        """Give everyone the same header, each starting from a different random nonce."""
        self.number += 1
        for _, pipe in self.members:
            pipe.send((self.number, prefix, target, secrets.randbits(52)))

    def collect(self, timeout):
        """Wait briefly for news. Returns a winning nonce for the current job, or None.

        Raises EOFError or OSError if a process has died.
        """
        winner = None
        # On Windows, a process that dies while starting doesn't close its pipe, so ask directly.
        if not all(process.is_alive() for process, _ in self.members):
            raise EOFError("a mining process ended unexpectedly")
        for pipe in wait([pipe for _, pipe in self.members], timeout):
            number, found, hashes = pipe.recv()
            self.history.append((time.monotonic(), hashes))
            if found is not None and number == self.number and winner is None:
                winner = found
        return winner

    def rate(self):
        now = time.monotonic()
        self.history = [(t, h) for t, h in self.history if now - t < 5]
        return sum(h for _, h in self.history) / max(1, min(5, now - self.started))
