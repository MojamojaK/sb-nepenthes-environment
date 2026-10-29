import datetime
import logging

logger = logging.getLogger(__name__)

# Jackery battery status ("bs"): 0 idle, 1 charging, 2 discharging.
# On mains the station passes wall power through and reports idle, so its
# input power reads 0 W either way; discharging is the outage signal.
BATTERY_DISCHARGING = 2

# Ignore readings older than this, so a lost BLE link falls back to normal mode
MAX_READING_AGE = datetime.timedelta(minutes=5)

_was_backup = False  # to log only when backup mode starts or ends


def task(data, now=None):
    global _was_backup
    now = now or datetime.datetime.now()
    jackery = data.get("jackery", {})
    reading_time = jackery.get("Datetime")
    fresh = reading_time is not None and now - reading_time <= MAX_READING_AGE
    backup_mode = fresh and jackery.get("BatteryStatus") == BATTERY_DISCHARGING
    if backup_mode and not _was_backup:
        logger.warning("Power outage: Jackery discharging at %s%%, backup mode on", jackery.get("Battery"))
    elif _was_backup and not backup_mode:
        logger.warning("Backup mode off (%s)", "mains power back" if fresh else "Jackery reading stale")
    _was_backup = backup_mode
    return {"backup_mode": backup_mode}
