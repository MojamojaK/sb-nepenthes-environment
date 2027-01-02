"""Runs one of the real scripts (nepenthes.py, healthcheck.py, auto_update.py) in the made-up world.

    python launch.py <script>

Nothing of the program is changed. Replaced is only what lies under it: the clock, the Bluetooth helper program, and the
way out to the network, which ends at this machine.
"""
import datetime
import os
import runpy
import select
import selectors  # noqa: F401  (before select is replaced: subprocess needs the real one)
import socket
import subprocess  # noqa: F401
import sys
import threading  # noqa: F401  (keeps the real clock for its own waits)
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "vendor")]
from clockfile import ClockFile  # noqa: E402

clock = ClockFile(os.environ["WORLD_CLOCK"])
GIVE_UP = 60  # real seconds: then a test hangs and should say so

# ── Clock ────────────────────────────────────────────────────────────────────

_sleep, _monotonic, _poll, _select = time.sleep, time.monotonic, select.poll, select.select


def sleep(seconds):
    if seconds <= 0.2:  # pexpect waits for a real process this way
        _sleep(seconds)
    clock.advance(seconds)


def _until(ready, end):
    """Waits for data, or until the made-up time `end`."""
    give_up = _monotonic() + GIVE_UP
    while True:
        found = ready()
        if found or (end is not None and clock.now() >= end):
            return found
        if _monotonic() > give_up:
            raise SystemExit("test world: nothing came for a minute, and the time didn't move either")


class Poll:
    def __init__(self):
        self._real = _poll()
        self.register, self.unregister = self._real.register, self._real.unregister

    def poll(self, timeout=None):
        end = None if timeout is None else clock.now() + timeout / 1000
        clock.count_poll()  # from here on the helper may move the time, so `end` has to be known
        return _until(lambda: self._real.poll(20), end)


def fake_select(r, w, x, timeout=None):
    end = None if timeout is None else clock.now() + timeout
    clock.count_poll()
    found = _until(lambda: (lambda f: f if any(f) else None)(_select(r, w, x, 0.02)), end)
    return found or ([], [], [])


class DateTime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(clock.now(), tz)


time.time = clock.now
time.time_ns = lambda: int(clock.now() * 1e9)
time.monotonic = clock.now
time.sleep = sleep
select.poll, select.select = Poll, fake_select
datetime.datetime = DateTime

# ── Network: this machine only. On a Mac sandbox-exec forces that for the whole process as well (harness.py). ──

LOCAL = {"localhost", "127.0.0.1", "::1"}
SWITCHBOT = ("api.switch-bot.com", 443)
_create_connection = socket.create_connection


def create_connection(address, *args, **kwargs):
    if address == SWITCHBOT:
        address = ("127.0.0.1", int(os.environ["WORLD_SWITCHBOT_PORT"]))
    return _create_connection(address, *args, **kwargs)


def only_here(event, args):
    if event == "socket.connect":
        host = args[1][0] if isinstance(args[1], tuple) else "localhost"
    elif event == "socket.getaddrinfo":
        host = args[0]
    else:
        return
    if host not in LOCAL:
        raise PermissionError(f"test world: no way out to {host}")


socket.create_connection = create_connection
sys.addaudithook(only_here)

# ── Bluetooth and AWS ────────────────────────────────────────────────────────

from bluepy import btle  # noqa: E402

btle.helperExe = os.path.join(os.environ["WORLD_BIN"], "bluepy-helper")

if sys.platform == "darwin":
    # On a Mac, awscrt puts a client certificate into the login Keychain. So there it connects without one; on Linux,
    # which the Pi and the CI run, it has to show it.
    from awscrt import io
    io.TlsContextOptions.create_client_with_mtls_from_path = staticmethod(lambda cert, key: io.TlsContextOptions())

script = sys.argv[1]
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
runpy.run_path(script, run_name="__main__")
