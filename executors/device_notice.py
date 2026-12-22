"""Tells the owner once when a meter or a plug isn't heard any more, and when it's back.

A device counts as unheard ("Valid": False) 15 minutes after its last advert. A dead meter is usually a flat battery.
"""
import json
import logging
import os
import time

from config.device_aliases import watch_only_aliases
from config.paths import DATA_DIR
from helpers import security_alerts
from helpers.state_file import write_json

logger = logging.getLogger(__name__)

STATE_PATH = os.path.join(DATA_DIR, "dead_meters.json")
TELL_AFTER = 1800      # seconds; right after a start a device may just not have been heard yet
TELL_ALL_AFTER = 300   # without any meter nothing is cooled or heated any more
ALL_METERS = "all meters"

_told = None   # what the owner knows about; saved, so a reboot doesn't tell them again
_since = {}


def _load():
    try:
        with open(STATE_PATH) as f:
            return {alias for alias in json.load(f) if isinstance(alias, str)}
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError) as e:
        logger.error("Can't read the unheard devices, starting over: %s", e)
    return set()


def _watch(name, heard, after, dead, back):
    """dead and back are (kind, detail)."""
    now = time.monotonic()
    if heard:
        _since.pop(name, None)
        if name in _told:
            _told.remove(name)
            write_json(STATE_PATH, sorted(_told))
            security_alerts.record(*back)
    elif name not in _told and now - _since.setdefault(name, now) >= after:
        _told.add(name)
        write_json(STATE_PATH, sorted(_told))
        security_alerts.record(*dead)


def task(data):
    global _told
    if _told is None:
        _told = _load()
    meters = data.get("meters", {}).get("v0", {})
    plugs = {a: p for a, p in data.get("plugs", {}).get("v0", {}).items() if a not in watch_only_aliases}
    if plugs and not any(plug.get("Valid", False) for plug in plugs.values()):
        return {}  # Bluetooth itself is down: the heartbeat stops, and one notice per device would only hide that
    any_meter = any(meter.get("Valid", False) for meter in meters.values())
    if meters:
        _watch(ALL_METERS, any_meter, TELL_ALL_AFTER,
               ("meter.all_dead", "No meter gives readings: cooling and heating are OFF until one is back. "
                                  "Check the batteries."),
               ("meter.back", "A meter gives readings again: cooling and heating go on"))
    for alias, meter in meters.items():
        _watch(alias, meter.get("Valid", False), TELL_AFTER,
               ("meter.dead", f"{alias} gives no readings: check its battery. "
                              + ("Cooling follows the other meter until it is back." if any_meter
                                 else "No other meter works either.")),
               ("meter.back", f"{alias} gives readings again"))
    for alias, plug in plugs.items():
        _watch(alias, plug.get("Valid", False), TELL_AFTER,
               ("plug.unseen", f"{alias} isn't heard over Bluetooth, so it may not do what it should. "
                               "Check that it has power, or unplug it for 10 seconds."),
               ("plug.seen", f"{alias} is heard again"))
    return {}
