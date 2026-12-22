"""Things worth showing in the web app: toggles, starts, reboots, refused settings.

nepenthes, healthcheck and auto_update are separate processes, so events go through a small file that
the Mac client (drivers/mac_client.py) sends and clears. Nothing here may raise.
"""
import contextlib
import datetime
import fcntl
import json
import logging
import os

from config.env import MAC_INGEST_URL
from config.paths import DATA_DIR

logger = logging.getLogger(__name__)

EVENTS_PATH = os.path.join(DATA_DIR, "events.jsonl")
MAX_BYTES = 500_000  # while the Mac is away for long, stop collecting rather than fill the card
REPEAT = datetime.timedelta(minutes=10)

_last_toggles = {}


@contextlib.contextmanager
def locked():
    """Between processes: an event written while the file is being taken away would be lost."""
    with open(EVENTS_PATH + ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def record(kind, detail):
    if not MAC_INGEST_URL:
        return
    try:
        if os.path.exists(EVENTS_PATH) and os.path.getsize(EVENTS_PATH) > MAX_BYTES:
            return
        line = json.dumps({"at": datetime.datetime.now().astimezone().isoformat(), "kind": kind, "detail": detail})
        with locked(), open(EVENTS_PATH, "a") as f:
            f.write(line + "\n")
    except OSError as e:
        logger.error("Can't record event %s: %s", kind, e)


def record_toggle(alias, on, ok, code):
    """One event per change; a toggle that keeps failing the same way is repeated every 10 minutes."""
    now = datetime.datetime.now()
    last = _last_toggles.get(alias)
    if last and last[0] == (on, ok) and not ok and now - last[1] < REPEAT:
        return
    _last_toggles[alias] = ((on, ok), now)
    state = "on" if on else "off"
    record("plug.toggle" if ok else "plug.toggle_failed", f"{alias} {state}" if ok else f"{alias} {state} (code {code})")


def record_start():
    try:
        with open("/proc/uptime") as f:
            uptime = f" {float(f.read().split()[0]):.0f} s after boot"
    except (OSError, ValueError, IndexError):
        uptime = ""
    record("pi.start", "nepenthes started" + uptime)
