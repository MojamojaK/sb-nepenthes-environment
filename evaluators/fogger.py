import logging
import time

from config.device_aliases import fogger_alias
from helpers.extract_data import extract_humidities, extract_current_humidity, extract_fogger_switch_state_and_power
from helpers import events
from config import settings

logger = logging.getLogger(__name__)

NO_POWER_FOR = 60       # seconds at 0 W before the fogger counts as empty: it reports 0 W just after switching on
TRY_AGAIN_AFTER = 900   # seconds; before, it was switched off and on in every cycle

_no_power_since = None
_off_until = None

def _has_no_power(switched_on, power):
    """True while a fogger that uses no power (out of water, broken) is left off."""
    global _no_power_since, _off_until
    now = time.monotonic()
    if _off_until is not None:
        if now < _off_until:
            return True
        _off_until = None
    if not switched_on or power >= 0.01:
        _no_power_since = None
        return False
    if _no_power_since is None:
        _no_power_since = now
    if now - _no_power_since < NO_POWER_FOR:
        return False
    logger.warning("Fogger uses no power although it is on, turning it off for %d minutes", TRY_AGAIN_AFTER // 60)
    events.record("fogger.no_power", f"{fogger_alias} uses no power although it is on")
    _no_power_since, _off_until = None, now + TRY_AGAIN_AFTER
    return True

def base_calculate_desired_fogger_state(current_datetime, data):
    humidities = extract_humidities(data)
    current_humidity = extract_current_humidity(humidities)
    if not current_humidity:
        logger.warning("Humidity unavailable, falling back to fogger ON")
        return True # Fallback: turns on fogger when humidity is unavailable
    desired = settings.active().humidity(current_datetime)
    logger.debug("Fogger base: current_humidity=%.1f desired_min=%.1f", current_humidity, desired)
    return current_humidity < desired

def calculate_desired_fogger_state(current_datetime, data):
    base_desired_state = base_calculate_desired_fogger_state(current_datetime, data)
    override = settings.active().plug_override(fogger_alias, current_datetime)
    if override is not None:
        logger.debug("Fogger override: %s", override)
        base_desired_state = override
    fogger_switch_state = extract_fogger_switch_state_and_power(data)
    return base_desired_state and not _has_no_power(*fogger_switch_state)

def evaluate_desired_fogger_state(current_datetime, data):
    desired = calculate_desired_fogger_state(current_datetime, data)
    logger.debug("Fogger desired state: %s", desired)
    return {
        "plugs": {
            "v0": {
                fogger_alias: {
                    "Desired": {"Switch": desired}
                }
            }
        }
    }