"""Tells key-watch (on Cloudflare) that the control loop is alive, so a dead or hung nepenthes is noticed.

Called after every finished cycle, it beats at most every BEAT_EVERY seconds from a thread of its own, so
the loop never waits for the network. A crash, a hang or a crash loop stops the beats, and key-watch reports
the silence. The same goes for healthcheck's watch over logins and sudo (WATCH_OK_PATH): without this, somebody
who stops cron would end the alerts and the restarts, and the beats would go on. It never beats on start-up: the first cycle comes after the scanner's warm-up. Without
KEY_WATCH_URL and KEY_WATCH_TOKEN it does nothing.
"""
import datetime
import http.client
import json
import logging
import os
import threading
import time
import urllib.parse

from config.env import KEY_WATCH_TOKEN, KEY_WATCH_URL
from config.paths import WATCH_OK_PATH

logger = logging.getLogger(__name__)

NAME = "nepenthes-pi"
BEAT_EVERY = 300  # seconds; key-watch reports 20 minutes of silence
TIMEOUT = 15
WATCH_MAX_AGE = 900  # seconds; healthcheck runs every minute, but can wait for uv sync

_last = None
_sending = threading.Lock()
_failing = False
_thread = None
_unwatched = False


def _is_watched():
    """Has healthcheck looked at the journal lately?"""
    global _unwatched
    try:
        watched = abs(time.time() - os.path.getmtime(WATCH_OK_PATH)) < WATCH_MAX_AGE
    except OSError:
        watched = False
    if not watched and not _unwatched:
        logger.warning("healthcheck doesn't watch the logins, so key-watch gets no beat")
    _unwatched = not watched
    return watched


def task(data):
    global _last, _thread
    if not KEY_WATCH_URL or not KEY_WATCH_TOKEN:
        return {}
    now = time.monotonic()
    if _last is not None and now - _last < BEAT_EVERY:
        return {}
    if not _is_watched():
        return {}
    if not _sending.acquire(blocking=False):
        return {}  # the last beat is still on its way
    _last = now
    at = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    _thread = threading.Thread(target=_send, args=(at,), name="key-watch", daemon=True)
    _thread.start()
    return {}


def _send(at):
    global _failing
    try:
        url = urllib.parse.urlsplit(KEY_WATCH_URL)
        if url.scheme != "https" or not url.hostname:
            raise ValueError("KEY_WATCH_URL must be an https URL")
        connection = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=TIMEOUT)
        try:
            connection.request("POST", url.path or "/beat", body=json.dumps({"beats": {NAME: at}}), headers={
                "Authorization": f"Bearer {KEY_WATCH_TOKEN}",
                "Content-Type": "application/json",
                "User-Agent": "nepenthes-pi/1.0",
            })
            response = connection.getresponse()
            response.read()
        finally:
            connection.close()
        if response.status != 204:
            raise OSError(f"HTTP {response.status}")
        if _failing:
            logger.info("key-watch takes the beats again")
        _failing = False
    except Exception as e:
        if not _failing:  # once per outage, not every five minutes
            logger.warning("key-watch beat failed, trying again later: %s", e)
        _failing = True
    finally:
        _sending.release()
