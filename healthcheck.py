#!/usr/bin/env python3

import fcntl
import os
import subprocess
import datetime
import json
import time

from config.paths import DATA_DIR, ROOT_BLUEPY_HELPER, WATCH_OK_PATH
from config.env import NEPENTHES_SCRIPT_PATH, BT_INTERFACE, MAC_SETTINGS
from config.settings import maintenance_now
from helpers import events, journal_watch, security_alerts
from helpers.logger import setup_logger

logger = setup_logger("healthcheck", max_bytes=2_000_000, packages=("helpers", "executors"))

MAINTANECE_MODE = False
# MAINTANECE_MODE = True

# Backoff intervals in minutes: 3, 5, 10, 30, 60
REBOOT_BACKOFF_MINUTES = [3, 5, 10, 30, 60]


STALE_AFTER = datetime.timedelta(minutes=3)
# The loop needs time to load, to hear a meter and to get the clock before its first heartbeat
START_GRACE = 300      # seconds
SYNC_TIMEOUT = 1200    # seconds; uv sync, when it has to download packages
COMMAND_TIMEOUT = 30   # seconds


def _run(command, timeout=COMMAND_TIMEOUT, **options):
    """subprocess.run that always ends. A command that hangs or is missing counts as failed."""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, **options)
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.error("%s failed: %s", " ".join(command[:3]), e)
        return subprocess.CompletedProcess(command, 1, "", str(e))


def _write(path, value):
    """In one step, so that no reader sees half a file."""
    try:
        with open(path + ".new", "w") as f:
            json.dump(value, f)
        os.replace(path + ".new", path)
    except OSError as e:
        logger.error("Can't write %s: %s", path, e)


def _get_reboot_history_path():
    return os.path.join(DATA_DIR, "reboot_history.json")


def _get_reboot_history():
    """Times of the last reboots. One from the future was written before the clock was set back: it must not
    hold reboots up until then."""
    now = datetime.datetime.now()
    try:
        with open(_get_reboot_history_path(), "r") as f:
            timestamps = json.load(f)["reboot_timestamps"]
        return [ts for ts in timestamps if datetime.datetime.fromisoformat(ts) <= now]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError) as e:
        logger.error("Can't read the reboot history, starting over: %s", e)
        return []


def _save_reboot_history(timestamps):
    _write(_get_reboot_history_path(), {"reboot_timestamps": timestamps})


def _get_reboot_backoff_minutes():
    """Return the required wait time in minutes based on total reboot count.
    Only resets when a successful heartbeat clears the history."""
    timestamps = _get_reboot_history()
    idx = min(len(timestamps), len(REBOOT_BACKOFF_MINUTES) - 1)
    return REBOOT_BACKOFF_MINUTES[idx]


def _should_reboot():
    """Check if enough time has passed since the last reboot given the backoff."""
    timestamps = _get_reboot_history()
    if not timestamps:
        return True
    last_reboot = datetime.datetime.fromisoformat(timestamps[-1])
    backoff = _get_reboot_backoff_minutes()
    logger.info(f"Reboot backoff: {backoff} minutes (total reboots: {len(timestamps)})")
    return datetime.datetime.now() - datetime.timedelta(minutes=backoff) > last_reboot


def _clear_reboot_history():
    """Clear reboot history after a successful heartbeat."""
    try:
        os.remove(_get_reboot_history_path())
    except FileNotFoundError:
        pass


def _record_reboot():
    """Record this reboot timestamp and prune old entries."""
    now = datetime.datetime.now()
    timestamps = _get_reboot_history()
    timestamps.append(now.isoformat())
    # Keep only reboots from the last 24 hours
    cutoff = now - datetime.timedelta(hours=24)
    timestamps = [ts for ts in timestamps if datetime.datetime.fromisoformat(ts) > cutoff]
    _save_reboot_history(timestamps)


def _get_nepenthes_pid():
    # The tmux session first, then a process started by hand
    for command in (["tmux", "list-panes", "-t", "nep-session", "-F", "#{pane_pid}"],
                    ["pgrep", "-o", "-f", "nepenthes.py"]):
        result = _run(command)
        pid = result.stdout.split()
        if result.returncode == 0 and pid and pid[0].isdigit():
            return int(pid[0])
    return -1


def _get_process_age(pid):
    """Seconds since the process started; a high number when unknown."""
    age = _run(["ps", "-o", "etimes=", "-p", str(pid)]).stdout.strip()
    return int(age) if age.isdigit() else START_GRACE


NEVER = datetime.datetime(1970, 1, 1)


def _get_heartbeat_timestamp():
    """NEVER when there is none. An unreadable file is read again first: one caught while it was being rewritten
    has rebooted a healthy Pi five times."""
    for _ in range(5):
        try:
            with open(os.path.join(DATA_DIR, "heartbeat.json"), "r") as f:
                return datetime.datetime.fromisoformat(json.load(f)["timestamp"])
        except FileNotFoundError:
            return NEVER
        except (OSError, ValueError, KeyError, TypeError):
            time.sleep(0.2)
    logger.error("The heartbeat file can't be read")
    return NEVER


def _is_stale(timestamp):
    # One from the future proves nothing: it is from before the clock was set back
    return not -datetime.timedelta(minutes=1) <= datetime.datetime.now() - timestamp <= STALE_AFTER


def _wait_for_next_heartbeat():
    logger.info("Waiting for next heartbeat")
    start_ts = _get_heartbeat_timestamp()
    # Timesout in 30s
    for _ in range(30):
        ts = _get_heartbeat_timestamp()
        if start_ts != ts:
            return
        time.sleep(1)

def _trigger_reboot():
    logger.info("Rebooting...")
    events.record("pi.reboot", "healthcheck: stale heartbeat")
    _run(["sudo", "reboot"])


def _uv_sync():
    logger.info("Running uv sync...")
    result = _run(["uv", "sync"], timeout=SYNC_TIMEOUT, cwd=os.path.dirname(os.path.abspath(__file__)))
    if result.returncode != 0:
        logger.error("uv sync failed: %s", result.stderr.strip())
    return result.returncode == 0


def _setcap_bluepy():
    """Grant BLE capabilities to bluepy-helper after uv sync."""
    if os.path.exists(ROOT_BLUEPY_HELPER):
        return  # root gave that one its rights; sudo no longer allows setcap
    project_dir = os.path.dirname(os.path.abspath(__file__))
    venv_dir = os.path.join(project_dir, ".venv")
    result = _run(["find", venv_dir, "-name", "bluepy-helper"])
    helper_path = result.stdout.strip()
    if not helper_path:
        logger.warning("bluepy-helper not found, skipping setcap")
        return
    result = _run(["sudo", "setcap", "cap_net_raw,cap_net_admin+eip", helper_path])
    if result.returncode != 0:
        logger.error("setcap failed: %s", result.stderr.strip())
    else:
        logger.info("setcap applied to %s", helper_path)


def _start_nep_process():
    _uv_sync()
    _setcap_bluepy()
    _run(["tmux", "new-session", "-d", "-s", "nep-session", "uv", "run", NEPENTHES_SCRIPT_PATH])
    logger.info("Started New Nepenthes Process: " + str(_get_nepenthes_pid()))

def _disable_bluetooth():
    _run(["sudo", "hciconfig", BT_INTERFACE, "down"])

def _enable_bluetooth():
    _run(["sudo", "hciconfig", BT_INTERFACE, "up"])

def _reenable_bluetooth():
    _disable_bluetooth()
    _enable_bluetooth()

def _reset_bluetooth_once(heartbeat):
    """One reset per outage. A reset every minute would cut off the very commands that should get through."""
    path = os.path.join(DATA_DIR, "bluetooth_reset.json")
    try:
        with open(path) as f:
            if json.load(f) == heartbeat.isoformat():
                return
    except (OSError, ValueError):
        pass
    _write(path, heartbeat.isoformat())
    _reenable_bluetooth()


def _watch_security():
    """Also in maintenance mode, which an intruder could switch on. Must never stop the health check."""
    try:
        journal_watch.check()
        # The beat to key-watch needs this file to be fresh (executors/key_watch.py)
        _write(WATCH_OK_PATH, datetime.datetime.now().isoformat())
    except Exception:
        logger.exception("Can't check the journal")
    security_alerts.flush()


def main():
    # A run that takes longer than a minute must not meet the next one: two would start nepenthes twice
    with open(os.path.join(DATA_DIR, "healthcheck.lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logger.info("The last run hasn't finished, leaving it to that one")
            return
        _check()


def _check():
    _watch_security()
    if MAINTANECE_MODE:
        return
    if MAC_SETTINGS and maintenance_now():
        logger.info("Maintenance mode (set in the web app), nothing checked")
        return
    # Script intended to be run every minute using crontab

    # Check for process
    nep_pid = _get_nepenthes_pid()
    logger.info("Nepenthes PID: " + str(nep_pid))
    if nep_pid < 0:
        _start_nep_process()
        return

    # Check for heartbeat
    _wait_for_next_heartbeat()
    hb_timestamp = _get_heartbeat_timestamp()
    logger.info("Heartbeat Timestamp: " + hb_timestamp.isoformat())
    if _is_stale(hb_timestamp):
        if _get_process_age(nep_pid) < START_GRACE:
            logger.info("Heartbeat stale, but nepenthes has only just started")
        elif _should_reboot():
            _record_reboot()
            _trigger_reboot()
        else:
            logger.info("Heartbeat stale but skipping reboot due to backoff")
            _reset_bluetooth_once(hb_timestamp)
    else:
        _clear_reboot_history()


if __name__ == "__main__":
    main()

