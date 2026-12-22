import time
import logging
from helpers.deep_update import deep_update

from drivers.plugmini import switchbotplugmini
from helpers import events, plug_refusals
from config.desired_states import PLUG_TASK_PRIORITY, PLUG_DEFAULT_DESIRED_STATES

logger = logging.getLogger(__name__)

IGNORED_AFTER = 180  # seconds of saying yes and staying as it was

_ignoring = {}  # alias -> (wish, when it was first told, the advert's time then)


def _ignores_it(alias, desired, advert_at):
    """True for a plug that says yes to every command and still advertises the old state."""
    now = time.monotonic()
    wish, since, first_advert = _ignoring.get(alias, (None, now, advert_at))
    if wish != desired:
        _ignoring[alias] = (desired, now, advert_at)
        return False
    # Without a newer advert nothing is known about the plug; that is what the notice about unheard plugs is for
    return now - since >= IGNORED_AFTER and advert_at != first_advert


def _switch(alias, mac_addr, on):
    try:
        return switchbotplugmini(mac_addr, "turnon" if on else "turnoff")
    except Exception:
        # Whatever happens with one plug, the others still have to be switched
        logger.exception("Unexpected error while switching %s", alias)
        return False, "0001"


def task(data):
    result = {}
    plugs = data.get("plugs", {}).get("v0", {})
    for alias in PLUG_TASK_PRIORITY:
        plug = plugs.get(alias, {})
        mac_addr = plug.get("MacAddress")
        if not mac_addr:
            continue
        default_desired_state = PLUG_DEFAULT_DESIRED_STATES.get(alias, False)
        current_switch_state = plug.get("Switch", not default_desired_state)
        desired_switch_state = plug.get("Desired", {}).get("Switch", default_desired_state)
        if current_switch_state == desired_switch_state:
            _ignoring.pop(alias, None)
            if plug.get("Valid", False):
                plug_refusals.settled(alias, desired_switch_state)
            continue
        if not plug_refusals.may_try(alias, desired_switch_state):
            logger.debug("%s refused its command, not trying again yet", alias)
            result = deep_update(result, {"plugs": {"v0": {alias: {"ToggleResult": False, "Code": "0000"}}}})
            continue
        logger.info("Toggling %s (%s) -> %s", alias, mac_addr, "turnon" if desired_switch_state else "turnoff")
        exec_result, result_code = _switch(alias, mac_addr, desired_switch_state)
        connected = result_code not in ("0000", "0001")
        if exec_result and _ignores_it(alias, desired_switch_state, plug.get("Datetime")):
            logger.warning("%s says yes to %s but doesn't do it", alias, desired_switch_state)
            exec_result = False
        logger.info("Toggle result for %s: success=%s code=%s", alias, exec_result, result_code)
        events.record_toggle(alias, desired_switch_state, exec_result, result_code)
        plug_refusals.note(alias, desired_switch_state, exec_result, connected)
        result = deep_update(result, {"plugs": {"v0": { alias: { "ToggleResult": exec_result, "Code": result_code } } } })
        time.sleep(1)
    return result
