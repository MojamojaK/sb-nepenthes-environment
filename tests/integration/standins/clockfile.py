"""The made-up time, shared by the test and every process it starts: 8 bytes with the time, 8 with a counter.

The time stands still unless somebody moves it, so a slow machine can't change a result.
"""
import fcntl
import mmap
import os
import struct


class ClockFile:
    def __init__(self, path, start=None):
        if start is not None:
            with open(path, "wb") as f:
                f.write(struct.pack("dQ", start, 0))
        self._file = open(path, "r+b")
        self._map = mmap.mmap(self._file.fileno(), 16)

    def now(self):
        return struct.unpack_from("d", self._map, 0)[0]

    def polls(self):
        """How often the program has begun to wait for a Bluetooth program: what came before has been taken in."""
        return struct.unpack_from("Q", self._map, 8)[0]

    def _locked(self, change):
        fd = os.open(self._file.name, os.O_RDWR)  # a lock of its own, so that threads exclude each other too
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            change()
        finally:
            os.close(fd)

    def advance(self, seconds):
        self._locked(lambda: struct.pack_into("d", self._map, 0, self.now() + seconds))

    def count_poll(self):
        self._locked(lambda: struct.pack_into("Q", self._map, 8, self.polls() + 1))
