import json
import os
import time
import logging

from config.paths import DATA_DIR
from config.env import SB_TOKEN, SB_SECRET_KEY
from config.device_aliases import allowed_names, watch_only_aliases
from drivers.switchbot_api import fetch_devices, build_device_config

logger = logging.getLogger(__name__)

_CACHE_PATH = os.path.join(DATA_DIR, "device_config.json")
_config = None
_last_refresh_time = 0
_REFRESH_INTERVAL = 3600  # 1 hour


def _read(path):
    """The device list, or None when there is none or it's damaged."""
    try:
        with open(path, "r") as f:
            config = json.load(f)
        plugs = config["plugs"]["v0"].values()
        for device in [*config["meters"]["v0"].values(), *plugs]:
            device["MacAddress"].lower()
        return config
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.error("%s can't be used: %s", path, e)
        return None


def _write(path, config):
    try:
        with open(path + ".new", "w") as f:
            json.dump(config, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + ".new", path)
    except OSError as e:
        logger.error("Can't save %s: %s", path, e)


def _load_cache():
    """The Pi no longer holds the key to fetch the list again, so a second copy stands by."""
    config, copy = _read(_CACHE_PATH), _read(_CACHE_PATH + ".copy")
    if config is None and copy is not None:
        logger.warning("Using the copy of the device list")
        _write(_CACHE_PATH, copy)
    elif config is not None and config != copy:
        _write(_CACHE_PATH + ".copy", config)
    return config or copy


def _save_cache(config):
    _write(_CACHE_PATH, config)
    _write(_CACHE_PATH + ".copy", config)


def _is_worse(new, old):
    """An answer without a device that was there before: more likely a fault at SwitchBot than one thrown away."""
    return old is not None and any(set(old.get(kind, {}).get("v0", {})) - set(new[kind]["v0"]) for kind in new)


def get_config():
    """Return cached device config. Fetches from API if no cache exists."""
    global _config
    if _config is not None:
        return _config
    _config = _load_cache()
    if _config is None:
        logger.info("No cached device config found, fetching from SwitchBot API")
        _config = refresh_config()
    return _config


def refresh_config():
    """Fetch device config from SwitchBot API and update cache.

    On failure, keeps the existing config (if any) so that a network
    outage does not wipe the known device list.
    """
    global _config, _last_refresh_time
    _last_refresh_time = time.monotonic()
    if not SB_TOKEN or not SB_SECRET_KEY:
        if _config is None:
            _config = _load_cache()
        if _config is None:
            logger.error("No saved device list, and no SwitchBot key to fetch one")
            _config = {"meters": {"v0": {}}, "plugs": {"v0": {}}}
        return _config
    try:
        device_list = fetch_devices(SB_TOKEN, SB_SECRET_KEY)
        config = build_device_config(device_list, allowed_names=allowed_names)
        if _is_worse(config, _config or _load_cache()):
            raise ValueError("known devices are missing in the answer; delete data/device_config.json* if that is right")
        _config = config
        _save_cache(_config)
        logger.info("Device config refreshed from SwitchBot API (%d meters, %d plugs)",
                     len(_config.get("meters", {}).get("v0", {})),
                     len(_config.get("plugs", {}).get("v0", {})))
    except Exception as e:
        logger.error("Failed to fetch device config from API: %s", e)
        if _config is None:
            _config = _load_cache() or {"meters": {"v0": {}}, "plugs": {"v0": {}}}
    return _config


def is_refresh_due():
    """Return True if enough time has elapsed since the last refresh."""
    return time.monotonic() - _last_refresh_time >= _REFRESH_INTERVAL


def should_refresh(data):
    """Return True if any configured device has never been seen by the BLE scanner.

    A device that has been seen will have a 'Datetime' field in its data.
    A device that is around but not responding will still have a 'Datetime'
    (just stale) - we do NOT refresh for those.
    """
    for device_type in ["meters", "plugs"]:
        devices = data.get(device_type, {}).get("v0", {})
        for alias, device_data in devices.items():
            if alias in watch_only_aliases:
                continue
            if "MacAddress" in device_data and "Datetime" not in device_data:
                logger.debug("Device %s has never been seen by scanner", alias)
                return True
    return False
