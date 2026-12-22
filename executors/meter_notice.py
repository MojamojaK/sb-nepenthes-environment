"""Tells the owner once when a meter stops giving readings (usually a flat battery), and when it's back."""
import json
import logging
import os
import time

from config.paths import DATA_DIR
from helpers import security_alerts

logger = logging.getLogger(__name__)

STATE_PATH = os.path.join(DATA_DIR, "dead_meters.json")
TELL_AFTER = 1800  # seconds without a valid reading; right after a start a meter may just not be seen yet

_told = None   # aliases the owner knows about; saved, so a reboot doesn't tell them again
_since = {}


def _load():
    try:
        with open(STATE_PATH) as f:
            return {alias for alias in json.load(f) if isinstance(alias, str)}
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError) as e:
        logger.error("Can't read the dead meters, starting over: %s", e)
    return set()


def _save():
    try:
        tmp = STATE_PATH + ".new"
        with open(tmp, "w") as f:
            json.dump(sorted(_told), f)
        os.replace(tmp, STATE_PATH)
    except OSError as e:
        logger.error("Can't save the dead meters: %s", e)


def task(data):
    global _told
    if _told is None:
        _told = _load()
    now = time.monotonic()
    for alias, meter in data.get("meters", {}).get("v0", {}).items():
        if meter.get("Valid", False):
            _since.pop(alias, None)
            if alias in _told:
                _told.remove(alias)
                _save()
                security_alerts.record("meter.back", f"{alias} gives readings again")
        elif alias not in _told and now - _since.setdefault(alias, now) >= TELL_AFTER:
            _told.add(alias)
            _save()
            security_alerts.record("meter.dead", f"{alias} gives no readings: check its battery. "
                                                 "Cooling follows the other meter until it is back.")
    return {}
