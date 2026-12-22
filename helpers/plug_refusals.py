"""Plugs that refuse their Bluetooth connection, so that one of them doesn't take the whole controller down.

A plug can stop taking connections while it still advertises (a phone's app holds it, or it hangs). Rebooting the
Pi doesn't help then, and stops control of every other plug. So a refusing plug is tried less and less often, the
owner is told which one it is, and the heartbeat goes on.

A stuck Bluetooth adapter looks the same from one plug, and there a reboot does help. So the heartbeat still stops
(healthcheck then reboots) while nothing shows that the adapter works:
- one plug refuses and no other plug has been switched since: until the Pi has rebooted once, or for BLOCK_FOR
- two or more refuse and none has been switched since: for as long as that lasts
"""
import datetime
import json
import logging
import os
import time

from config.paths import DATA_DIR
from helpers import security_alerts
from helpers.state_file import write_json

logger = logging.getLogger(__name__)

STATE_PATH = os.path.join(DATA_DIR, "plug_refusals.json")
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
RETRY_AFTER = [0, 0, 30, 60, 120, 300]  # seconds after the 1st, 2nd, ... failure; then the last one
TELL_AFTER = 120        # seconds; most failures are gone on the next try
BLOCK_FOR = 600         # seconds; healthcheck reboots after 3 minutes without a heartbeat
TELL_AGAIN = datetime.timedelta(hours=6)  # an alert at night makes no sound
FORGET = datetime.timedelta(hours=24)     # an old refusal must not use up the reboot of a new one

_refusals = None  # alias -> what is saved, plus the monotonic times below, which mean nothing after a restart


def _boot_id():
    try:
        with open(BOOT_ID_PATH) as f:
            return f.read().strip()
    except OSError:
        return None


def _load():
    global _refusals
    if _refusals is not None:
        return _refusals
    _refusals = {}
    try:
        with open(STATE_PATH) as f:
            saved = json.load(f)
        now = datetime.datetime.now()
        for alias, r in saved.items():
            since = datetime.datetime.fromisoformat(r["since"])
            told = r["told"] and datetime.datetime.fromisoformat(r["told"])
            if now - since < FORGET:
                _refusals[alias] = {"on": bool(r["on"]), "since": since, "boot": r["boot"], "told": told,
                                    "count": 0, "first": time.monotonic(), "next": 0, "adapter_works": False,
                                    "over": None}
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.error("Can't read the refusing plugs, starting over: %s", e)
        _refusals = {}
    return _refusals


def _save():
    """Never raises: a full card must not stop the control loop."""
    write_json(STATE_PATH, {alias: {"on": r["on"], "since": r["since"].isoformat(), "boot": r["boot"],
                                    "told": r["told"] and r["told"].isoformat()} for alias, r in _refusals.items()})


def may_try(alias, on):
    """False while a refusing plug is left alone. A change of mind (on instead of off) is tried at once."""
    r = _load().get(alias)
    return r is None or r["on"] != on or r["over"] is not None or time.monotonic() >= r["next"]


def note(alias, on, ok, connected=False):
    """Take in the result of one try. connected: it failed, but the plug did take the connection."""
    refusals = _load()
    now = time.monotonic()
    if ok:
        for other in refusals.values():
            other["adapter_works"] = True
        r = refusals.pop(alias, None)
        if r is not None:
            _save()
            if r["told"]:
                security_alerts.record("plug.answers", f"{alias} can be switched again")
        return
    r = refusals.get(alias)
    if r is not None and r["over"] is not None:
        # It wasn't needed for a while, so this is a new failure: the old one's age must not make it count as known
        if now - r["over"] >= FORGET.total_seconds():
            del refusals[alias]
            r = None
        else:
            r.update(count=0, first=now, adapter_works=False, over=None)
    if r is None:
        r = refusals[alias] = {"on": on, "since": datetime.datetime.now(), "boot": _boot_id(), "told": None,
                               "count": 0, "first": now, "next": 0, "adapter_works": False, "over": None}
        _save()
    elif r["on"] != on:
        r.update(on=on, told=None, count=0, first=now)
        _save()
    if connected:
        r["adapter_works"] = True
    r["next"] = now + RETRY_AFTER[min(r["count"], len(RETRY_AFTER) - 1)]
    r["count"] += 1
    wall = datetime.datetime.now()
    if now - r["first"] >= TELL_AFTER and (r["told"] is None or wall - r["told"] >= TELL_AGAIN):
        wish, stays = ("on", "off") if on else ("off", "ON")
        security_alerts.record("plug.refused", f"{alias} doesn't take its commands: it should be {wish} and "
                                               f"seems to stay {stays}. Close the SwitchBot app, or unplug it for 10 seconds.")
        r["told"] = wall
        _save()


def settled(alias, on):
    """The plug is as wished without another try: it did take the command after all, or the wish has changed."""
    r = _load().get(alias)
    if r is None:
        return
    if r["on"] == on:
        # Says nothing about the adapter: somebody may have pressed the plug's button
        del _refusals[alias]
        _save()
        if r["told"]:
            security_alerts.record("plug.answers", f"{alias} is as it should be again")
    elif r["over"] is None:
        r["over"] = time.monotonic()


def _may_be_adapter(r, others_refuse):
    if r is None:
        return True
    if others_refuse:
        return True
    return r["boot"] == _boot_id() and time.monotonic() - r["first"] < BLOCK_FOR


def blocks_heartbeat(failing):
    """True when the plugs that failed in this cycle may mean a stuck Bluetooth adapter."""
    refusals = _load()
    unexplained = [a for a in failing if a not in refusals or not refusals[a]["adapter_works"]]
    return any(_may_be_adapter(refusals.get(a), len(unexplained) > 1) for a in unexplained)
