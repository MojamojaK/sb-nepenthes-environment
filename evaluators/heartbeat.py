import logging

from config.device_aliases import watch_only_aliases
from helpers import plug_refusals

logger = logging.getLogger(__name__)

def task(data):
    should_heartbeat = True
    meters = data.get("meters", {}).get("v0", {})
    plugs = {alias: p for alias, p in data.get("plugs", {}).get("v0", {}).items() if alias not in watch_only_aliases}
    # Meters fall back to the remaining valid meters, so only block when none are valid
    for alias, meter in meters.items():
        if not meter.get("Valid", False):
            logger.debug("Meter %s is invalid, falling back to other meters", alias)
    if not any(meter.get("Valid", False) for meter in meters.values()):
        logger.debug("Heartbeat blocked: no valid meters")
        should_heartbeat = False
    for alias, plug in plugs.items():
        if not plug.get("Valid", False):
            logger.debug("Heartbeat blocked: plug %s is invalid", alias)
        if not plug.get("ToggleResult", True):
            logger.debug("Plug %s toggle failed", alias)
        should_heartbeat = should_heartbeat and plug.get("Valid", False)
    failing = [alias for alias, plug in plugs.items() if not plug.get("ToggleResult", True)]
    if plug_refusals.blocks_heartbeat(failing):
        logger.debug("Heartbeat blocked: %s failed, and the Bluetooth adapter may be stuck", ", ".join(failing))
        should_heartbeat = False
    if len(plugs) == 0 or len(meters) == 0:
        logger.warning("Heartbeat blocked: no plugs (%d) or no meters (%d) found", len(plugs), len(meters))
        should_heartbeat = False
    logger.debug("Heartbeat evaluation: should_heartbeat=%s", should_heartbeat)
    return { "should_heartbeat": should_heartbeat }
