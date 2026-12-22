"""Three answers to "is everything fine?", because they lead to different things:

in_control        The loop runs and Bluetooth works, so plugs can be switched. healthcheck reboots without it.
loop_alive        The same, once this process has run for STEADY_AFTER. AWS switches the heating and cooling off when it
                  stays away; a loop that keeps crashing must look like silence there.
should_heartbeat  Also every plug and at least one meter is heard. AWS pages the owner when it stays away.

One flaky plug used to reboot the Pi and make AWS switch plugs off that the Pi switched on again.
"""
import logging
import time

from config.device_aliases import watch_only_aliases
from helpers import plug_refusals

logger = logging.getLogger(__name__)

STEADY_AFTER = 300  # seconds

_started = None


def task(data):
    global _started
    now = time.monotonic()
    if _started is None:
        _started = now
    meters = data.get("meters", {}).get("v0", {})
    plugs = {alias: p for alias, p in data.get("plugs", {}).get("v0", {}).items() if alias not in watch_only_aliases}

    in_control = any(plug.get("Valid", False) for plug in plugs.values())
    if not in_control:
        logger.warning("Heartbeat blocked: none of the %d plugs is heard", len(plugs))
    failing = [alias for alias, plug in plugs.items() if not plug.get("ToggleResult", True)]
    if plug_refusals.blocks_heartbeat(failing):
        logger.debug("Heartbeat blocked: %s failed, and the Bluetooth adapter may be stuck", ", ".join(failing))
        in_control = False

    # Meters fall back to the remaining valid meters, so it takes all of them
    unheard = [alias for alias, plug in plugs.items() if not plug.get("Valid", False)]
    any_meter = any(meter.get("Valid", False) for meter in meters.values())
    should_heartbeat = in_control and any_meter and not unheard
    logger.debug("Heartbeat evaluation: in_control=%s should_heartbeat=%s any_meter=%s unheard=%s",
                 in_control, should_heartbeat, any_meter, unheard)
    return {"in_control": in_control, "loop_alive": in_control and now - _started >= STEADY_AFTER,
            "should_heartbeat": should_heartbeat}
