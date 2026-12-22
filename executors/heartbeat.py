import datetime
import os
import logging

from config.paths import DATA_DIR
from helpers.state_file import write_json

logger = logging.getLogger(__name__)


def _do_heartbeat():
    # In one step: healthcheck reads the file, and rebooted a healthy Pi over a half-written one
    if write_json(os.path.join(DATA_DIR, "heartbeat.json"), {"timestamp": datetime.datetime.now().isoformat()}):
        logger.debug("Heartbeat written")


def task(data):
    """For healthcheck, which reboots the Pi when it stops: is the loop running, and can it switch anything?"""
    if data.get("in_control", False):
        _do_heartbeat()
    else:
        logger.debug("Heartbeat skipped (in_control=False)")
    return {}
