import datetime
import json
import logging
import subprocess
import sys
import time

from config.paths import PROJECT_ROOT
from drivers.jackery import advertisement_from_scan_entry

logger = logging.getLogger(__name__)

# Reading every minute also keeps the station's Bluetooth awake: it switches
# its radio off a few minutes after the last connection.
POLL_INTERVAL_SECONDS = 60
# Each read runs in its own process so a hung bluepy call can be killed
# without stalling the control loop.
READ_TIMEOUT_SECONDS = 20
# Only connect when the station advertised recently.  bluepy has no connect
# timeout and BlueZ takes ~20 s to give up on an absent device, so blind
# attempts while its radio is off would stall the scans.
SEEN_WITHIN_SECONDS = 30


class JackeryPoller:
    '''Reads the Jackery between scans. Never raises; a failed read just
    yields no new reading, and power_outage treats stale data as mains power.
    The session key stays here, never in the pipeline data (which is logged
    and pushed over MQTT).
    '''

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.station = None   # (address, addr_type, key)
        self.serial = None
        self.last_attempt = None
        self.last_seen = None
        self.failures = 0

    def on_discovery(self, dev):
        '''Scanner hook: learn the station's address and key from its advertisement.'''
        try:
            adv = advertisement_from_scan_entry(dev)
        except Exception as e:
            logger.debug("Ignoring undecodable advertisement from %s: %s", getattr(dev, "addr", "?"), e)
            return
        if adv is None:
            return
        if self.station is None or self.station[0] != dev.addr:
            logger.info("Jackery found: %s serial=%s model=%s", dev.addr, adv["Serial"], adv["Model"])
        self.station = (dev.addr, adv["AddrType"], adv["Key"])
        self.serial = adv["Serial"]
        self.last_seen = self.clock()

    def poll(self):
        '''@return : {"jackery": {...}} with a fresh reading, or None'''
        if self.station is None:
            return None
        now = self.clock()
        if now - self.last_seen > SEEN_WITHIN_SECONDS:
            return None
        if self.last_attempt is not None and now - self.last_attempt < POLL_INTERVAL_SECONDS:
            return None
        self.last_attempt = now
        address, addr_type, key = self.station
        try:
            result = subprocess.run(
                [sys.executable, "-m", "drivers.jackery", "read", address, addr_type],
                input=key.hex(), capture_output=True, text=True, timeout=READ_TIMEOUT_SECONDS,
                cwd=PROJECT_ROOT,
            )
            if result.returncode != 0:
                raise RuntimeError(f"exit {result.returncode}: {result.stderr.strip()[-200:]}")
            status = json.loads(result.stdout.strip().splitlines()[-1])
            if not isinstance(status, dict):
                raise ValueError("unexpected output")
        except Exception as e:
            self.failures += 1
            level = logging.WARNING if self.failures in (1, 5) or self.failures % 60 == 0 else logging.DEBUG
            logger.log(level, "Jackery read failed (%d in a row): %s", self.failures, e)
            return None
        if self.failures:
            logger.info("Jackery read recovered after %d failures", self.failures)
        self.failures = 0
        status.update({"Serial": self.serial, "Datetime": datetime.datetime.now()})
        return {"jackery": status}
