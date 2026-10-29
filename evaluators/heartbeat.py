import logging

from config.device_aliases import room_meter_alias

logger = logging.getLogger(__name__)

def task(data):
    should_heartbeat = True
    # The room meter is for reporting only; it must not keep the heartbeat alive
    meters = {alias: m for alias, m in data.get("meters", {}).get("v0", {}).items() if alias != room_meter_alias}
    plugs = data.get("plugs", {}).get("v0", {})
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
            logger.debug("Heartbeat blocked: plug %s toggle failed", alias)
        should_heartbeat = should_heartbeat and plug.get("Valid", False)
        should_heartbeat = should_heartbeat and plug.get("ToggleResult", True)
    if len(plugs) == 0 or len(meters) == 0:
        logger.warning("Heartbeat blocked: no plugs (%d) or no meters (%d) found", len(plugs), len(meters))
        should_heartbeat = False
    logger.debug("Heartbeat evaluation: should_heartbeat=%s", should_heartbeat)
    return { "should_heartbeat": should_heartbeat }
