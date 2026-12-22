"""Security notices: who logged in, who used sudo, what new code is about to run.

Each notice goes out two ways that don't depend on each other: over MQTT to AWS, which emails and pushes
the ones marked as alerts and logs the rest off this Pi, and to the Mac server as an event. nepenthes,
healthcheck and auto_update are separate processes, so notices wait in a small file until flush().
"""
import datetime
import fcntl
import json
import logging
import os
import time

from config.paths import DATA_DIR
from helpers import events

logger = logging.getLogger(__name__)

OUTBOX_PATH = os.path.join(DATA_DIR, "security_outbox.jsonl")
MAX_BYTES = 200_000      # AWS away for long: keep the oldest notices, which show how it began
MAX_DETAIL = 300
FULL = "notices.dropped"
BATCH = 50               # an AWS IoT message may hold 128 KB
RETRY_AFTER = 300        # seconds; don't slow healthcheck down every minute while the network is away


def clean(text):
    """One printable ASCII line: names in logs and commits come from others and must not forge a notice."""
    return "".join(c if " " <= c <= "~" else "?" for c in str(text))[:MAX_DETAIL]


class _Locked:
    """Holds an exclusive lock between processes on <outbox>.<name>."""

    def __init__(self, name):
        self._path = f"{OUTBOX_PATH}.{name}"

    def __enter__(self):
        self._file = open(self._path, "w")
        fcntl.flock(self._file, fcntl.LOCK_EX)

    def __exit__(self, *_):
        self._file.close()


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return []
    notices = []
    for line in lines:
        try:  # a power cut can leave half a line
            notices.append(json.loads(line))
        except ValueError:
            pass
    return notices


def record(kind, detail, alert=True):
    """Queue one notice. alert=False is only logged off the Pi, without telling the owner. Never raises."""
    detail = clean(detail)
    try:
        with _Locked("lock"):
            waiting = _read(OUTBOX_PATH)
            if any(n.get("kind") == kind and n.get("detail") == detail for n in waiting):
                return  # already on its way
            if waiting and os.path.getsize(OUTBOX_PATH) > MAX_BYTES:
                # Say once that something is missing, instead of dropping it silently
                if any(n.get("kind") == FULL for n in waiting):
                    return
                kind, detail, alert = FULL, "Too many notices are waiting: later ones are only in the Pi's own logs", True
            with open(OUTBOX_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": datetime.datetime.now().astimezone().isoformat(),
                                    "kind": kind, "detail": detail, "alert": alert}) + "\n")
    except OSError as e:
        logger.error("Can't record security notice %s: %s", kind, e)
    events.record(f"security.{kind}", detail)


def _payloads(notices):
    for key, wanted in (("security_alert", True), ("security_log", False)):
        chosen = [{k: n.get(k) for k in ("at", "kind", "detail")} for n in notices if n.get("alert", True) is wanted]
        for i in range(0, len(chosen), BATCH):
            yield {key: chosen[i:i + BATCH]}


def _recently_failed(marker):
    try:
        return 0 <= time.time() - os.path.getmtime(marker) < RETRY_AFTER
    except OSError:
        return False


def flush(force=False):
    """Send what waits. True when nothing is left. A notice may arrive twice, but is never dropped unsent."""
    sending, failed = OUTBOX_PATH + ".sending", OUTBOX_PATH + ".failed"
    try:
        if not os.path.exists(sending) and not os.path.exists(OUTBOX_PATH):
            return True
        if not force and _recently_failed(failed):
            return False
        with _Locked("send"):
            while True:
                if not os.path.exists(sending):
                    with _Locked("lock"):
                        if not os.path.exists(OUTBOX_PATH):
                            break
                        os.replace(OUTBOX_PATH, sending)
                # Imported here: awscrt takes seconds to load on a Pi Zero, and most minutes have nothing to send.
                from executors.security_push import publish
                publish(list(_payloads(_read(sending))))
                os.remove(sending)
        if os.path.exists(failed):
            os.remove(failed)
        return True
    except Exception as e:
        logger.error("Can't send security notices, trying again: %s", e)
        try:
            with open(failed, "w"):
                pass
        except OSError:
            pass
        return False
