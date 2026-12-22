#!/usr/bin/env python3
# coding: UTF-8

import bluepy
import json
import copy
import os
import time

from helpers.deep_update import deep_update
from helpers.logger import setup_logger, setup_data_logger
from drivers.scanner import SwitchbotScanDelegate
from config import settings
from config.env import MAC_SETTINGS
from config.device_config_store import get_config, should_refresh, refresh_config, is_refresh_due
from evaluators import data_validity as evaluate_data_validity
from evaluators import plug_state as evaluate_plug_state
from evaluators import overloaded as evaluate_overloaded
from evaluators import heartbeat as evaluate_heartbeat
from executors import desired_states as execute_desired_states
from executors import heartbeat as execute_heartbeat
from executors import log_push as execute_log_push
from executors import mac_push as execute_mac_push
from executors import key_watch as execute_key_watch
from executors import device_notice as execute_device_notice
from helpers import events

logger = setup_logger("nepenthes", debug_minutes=5,
                      packages=("config", "drivers", "evaluators", "executors", "helpers"))
data_logger = setup_data_logger("nepenthes")

_data = {}

WARMUP_SCANS = 3
MAX_WAIT = 120  # seconds for the first meter and the clock
# systemd-timesyncd makes this file once it has set the clock. Until then the time is that of the last shutdown.
TIMESYNC_DIR = "/run/systemd/timesync"


def on_update(new_data):
    global _data
    _data = deep_update(_data, new_data)


def _build_scanner(config):
    return bluepy.btle.Scanner().withDelegate(SwitchbotScanDelegate(config, on_update))


def _process(data):
    data = deep_update(data, evaluate_data_validity.task(data))
    data = deep_update(data, evaluate_plug_state.task(data))
    data = deep_update(data, execute_desired_states.task(data))
    data = deep_update(data, evaluate_overloaded.task(data))
    data = deep_update(data, evaluate_heartbeat.task(data))
    data = deep_update(data, execute_heartbeat.task(data))
    data = deep_update(data, execute_log_push.task(data))
    data = deep_update(data, execute_mac_push.task(data))
    data = deep_update(data, execute_device_notice.task(data))
    data = deep_update(data, execute_key_watch.task(data))  # last: the whole cycle got through
    return data


def _still_waiting_for(data, waited):
    """What the first decision should wait for, or None.

    Without a meter, everything would be switched off only to be switched on again seconds later. With the clock
    from before an outage, the wrong hour's temperatures would count."""
    if waited >= MAX_WAIT:
        return None
    if not any("Datetime" in meter for meter in data.get("meters", {}).get("v0", {}).values()):
        return "a meter"
    if os.path.isdir(TIMESYNC_DIR) and not os.path.exists(os.path.join(TIMESYNC_DIR, "synchronized")):
        return "the clock"
    return None


def main():
    global _data
    if MAC_SETTINGS:
        settings.load_saved()
    events.record_start()
    device_config = get_config()
    scanner = _build_scanner(device_config)
    i = 0
    started = time.monotonic()
    ready = False
    warmup_refreshed = False

    while True:
        try:
            scanner.scan(timeout=5, passive=False)
        except bluepy.btle.BTLEDisconnectError as e:
            logger.warning("BLE disconnect error during scan: %s", e)
        except Exception as e:
            logger.error("Unexpected error during BLE scan: %s", e)

        data = deep_update(device_config, copy.deepcopy(_data))

        if i < WARMUP_SCANS:
            logger.info("Skipping head data (scan %d/%d).", i + 1, WARMUP_SCANS)
            i += 1
            continue

        # After warmup, check if any device was never seen by the scanner
        if not warmup_refreshed and should_refresh(data):
            logger.info("Devices missing from BLE scan, refreshing config from SwitchBot API")
            device_config = refresh_config()
            _data = {}
            scanner = _build_scanner(device_config)
            warmup_refreshed = True
            i = 0
            continue

        # Periodic refresh (hourly)
        if is_refresh_due():
            logger.info("Hourly config refresh from SwitchBot API")
            device_config = refresh_config()
            scanner = _build_scanner(device_config)

        if not ready:
            waiting = _still_waiting_for(data, time.monotonic() - started)
            if waiting:
                logger.info("Waiting for %s before switching anything", waiting)
                # healthcheck would take the silence for a hang
                execute_heartbeat.task({"in_control": any("Datetime" in p for p in data["plugs"]["v0"].values())})
                continue
            ready = True

        logger.debug("--- Processing cycle %d ---", i)
        data = _process(data)
        logger.debug("should_heartbeat=%s", data.get("should_heartbeat", False))
        data_logger.info(json.dumps(data, indent=4, sort_keys=True, default=str))
        i += 1


def run():
    try:
        main()
    except Exception:
        logger.exception("Fatal crash")
        raise


if __name__ == "__main__":
    run()
