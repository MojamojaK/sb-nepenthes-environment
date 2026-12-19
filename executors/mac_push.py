"""Hands each minute's state to the Mac client. Never waits and never raises: the Mac is optional."""
import json
import logging
import os
import time
import datetime

from config import settings
from config.env import MAC_INGEST_URL, MAC_CF_ACCESS_CLIENT_ID, MAC_CF_ACCESS_CLIENT_SECRET, MAC_SETTINGS
from config.paths import DATA_DIR
from drivers.mac_client import MacClient

logger = logging.getLogger(__name__)

INTERVAL = 60  # seconds

_client = None
_last_push = None


def _get_client():
    global _client
    if _client is None:
        _client = MacClient(MAC_INGEST_URL, MAC_CF_ACCESS_CLIENT_ID, MAC_CF_ACCESS_CLIENT_SECRET,
                            os.path.join(DATA_DIR, "mac_queue.jsonl"), pull_settings=MAC_SETTINGS)
    return _client


def _default(o):
    return o.astimezone().isoformat() if hasattr(o, "isoformat") else str(o)


def _without_addresses(value):
    if isinstance(value, dict):
        return {k: _without_addresses(v) for k, v in value.items() if k != "MacAddress"}
    return value


def build_cycle(data, now):
    current = settings.active()
    state = {**_without_addresses(data),
             "settings_version": current.version,
             "maintenance": current.in_maintenance(now)}
    return json.dumps({"cycle_at": _default(now), "state": state}, sort_keys=True, default=_default)


def task(data):
    global _last_push
    if not MAC_INGEST_URL:
        return {}
    try:
        tick = time.monotonic()
        if _last_push is not None and tick - _last_push < INTERVAL:
            return {}
        _last_push = tick
        _get_client().submit(build_cycle(data, datetime.datetime.now()))
    except Exception as e:
        logger.error("Can't hand readings to the Mac client: %s", e)
    return {}
