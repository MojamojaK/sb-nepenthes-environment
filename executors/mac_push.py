"""Sends each cycle's state to the Mac server (nepenthes-server) through Cloudflare.

Off unless MAC_INGEST_URL is set in .env, together with the Cloudflare Access service token
(MAC_CF_ACCESS_CLIENT_ID, MAC_CF_ACCESS_CLIENT_SECRET). It runs beside the MQTT log push during the
parallel run, and changes nothing about what is sent to AWS.

The control loop never waits on the Mac: task() adds the state to a queue on the SD card at most once
a minute, and a background thread sends the queue oldest first. While the Mac or the tunnel is down the
queue keeps the last MAX_QUEUE cycles (24 hours) and the oldest are dropped beyond that.
"""
import datetime
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request

from config.paths import DATA_DIR
from config.env import MAC_INGEST_URL, MAC_CF_ACCESS_CLIENT_ID, MAC_CF_ACCESS_CLIENT_SECRET

logger = logging.getLogger(__name__)

QUEUE_PATH = os.path.join(DATA_DIR, "mac_queue.jsonl")
INTERVAL_SECONDS = 60
MAX_QUEUE = 1440          # 24 hours at one cycle a minute
BATCH = 50                # cycles per request; the server takes up to 200 and 1 MB
TIMEOUT_SECONDS = 30
MAX_BACKOFF_SECONDS = 600
# Replies that mean this batch can never be stored as it is; anything else is retried.
DROP_STATUSES = {400, 413, 415}

_lock = threading.Lock()
_wake = threading.Event()
_thread = None
_last_enqueued = None     # time.monotonic() of the last cycle added to the queue
_warned_config = False


def enabled():
    return bool(MAC_INGEST_URL and MAC_CF_ACCESS_CLIENT_ID and MAC_CF_ACCESS_CLIENT_SECRET)


def default(o):
    if hasattr(o, "isoformat"):
        return o.astimezone().isoformat()
    return str(o)


def _scrub(o):
    """A copy without MAC addresses, which the Mac doesn't need."""
    if isinstance(o, dict):
        return {k: _scrub(v) for k, v in o.items() if k != "MacAddress"}
    if isinstance(o, list):
        return [_scrub(v) for v in o]
    return o


def make_entry(data, now=None):
    now = now or datetime.datetime.now().astimezone()
    return {"cycle_at": now.isoformat(), "state": _scrub(data)}


def _read_lines():
    try:
        with open(QUEUE_PATH, "r") as f:
            return [line for line in f if line.strip()]
    except FileNotFoundError:
        return []


def _write_lines(lines):
    tmp = QUEUE_PATH + ".tmp"
    with open(tmp, "w") as f:
        f.writelines(lines)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, QUEUE_PATH)


def enqueue(entry):
    line = json.dumps(entry, sort_keys=True, default=default) + "\n"
    with _lock:
        lines = _read_lines()
        lines.append(line)
        if len(lines) > MAX_QUEUE:
            dropped = len(lines) - MAX_QUEUE
            lines = lines[dropped:]
            logger.warning("Mac push queue full: dropped the %d oldest cycles", dropped)
            _write_lines(lines)
        else:
            with open(QUEUE_PATH, "a") as f:
                f.write(line)


def _cycle_at(line):
    try:
        return json.loads(line).get("cycle_at")
    except (json.JSONDecodeError, AttributeError):
        return None


def _remove(sent):
    """Removes the sent cycles, keeping any added or trimmed meanwhile."""
    with _lock:
        _write_lines([line for line in _read_lines() if _cycle_at(line) not in sent])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect means Cloudflare Access wants a login: the token wasn't accepted. Following it
    # would answer 200 with a login page and the batch would look stored.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def post(lines):
    """Sends one batch. Returns (status, stored) where stored is True only for the server's own OK."""
    body = ('{"cycles":[' + ",".join(line.strip() for line in lines) + "]}").encode()
    req = urllib.request.Request(MAC_INGEST_URL, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "CF-Access-Client-Id": MAC_CF_ACCESS_CLIENT_ID,
        "CF-Access-Client-Secret": MAC_CF_ACCESS_CLIENT_SECRET,
        "User-Agent": "nepenthes-pi",
    })
    try:
        with _opener.open(req, timeout=TIMEOUT_SECONDS) as res:
            status = res.status
            reply = res.read(65536)
    except urllib.error.HTTPError as e:
        return e.code, False
    try:
        ok = json.loads(reply).get("ok") is True
    except (json.JSONDecodeError, AttributeError):
        ok = False
    return status, status == 200 and ok


def send_pending():
    """Sends the queue oldest first until it is empty or a batch fails. Returns True when empty."""
    while True:
        with _lock:
            lines = _read_lines()[:BATCH]
        if not lines:
            return True
        try:
            status, stored = post(lines)
        except Exception as e:  # network down, DNS, TLS, timeout
            logger.warning("Mac push failed: %s", e)
            return False
        sent = {_cycle_at(line) for line in lines}
        if stored:
            _remove(sent)
            logger.debug("Mac push: sent %d cycles", len(lines))
            continue
        if status in DROP_STATUSES:
            _remove(sent)
            logger.error("Mac push: server refused %d cycles (HTTP %s); dropped them", len(lines), status)
            continue
        logger.warning("Mac push: HTTP %s; will retry", status)
        return False


def _step(backoff):
    """Waits for a new cycle or the backoff, sends what is queued, and returns the next wait."""
    _wake.wait(timeout=backoff)
    _wake.clear()
    try:
        ok = send_pending()
    except Exception:
        logger.exception("Mac push sender error")
        ok = False
    return INTERVAL_SECONDS if ok else min(backoff * 2, MAX_BACKOFF_SECONDS)


def _run():  # pragma: no cover - loops for the life of the process; _step is tested
    backoff = INTERVAL_SECONDS
    while True:
        backoff = _step(backoff)


def _ensure_thread():
    global _thread
    if _thread is None or not _thread.is_alive():
        _thread = threading.Thread(target=_run, name="mac-push", daemon=True)
        _thread.start()


def task(data):
    global _last_enqueued, _warned_config
    if not MAC_INGEST_URL:
        return {}
    if not enabled():
        if not _warned_config:
            logger.error("MAC_INGEST_URL is set but the Access service token is missing; Mac push is off")
            _warned_config = True
        return {}
    now = time.monotonic()
    if _last_enqueued is not None and now - _last_enqueued < INTERVAL_SECONDS:
        return {}
    try:
        enqueue(make_entry(data))
    except Exception as e:
        logger.error("Mac push queue error: %s", e)
        return {}
    _last_enqueued = now
    _ensure_thread()
    _wake.set()
    return {}
