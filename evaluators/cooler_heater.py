import datetime
import math
import logging

from config.device_aliases import air_meter_aliases, cooler_aliases, pump_alias, heater_aliases,\
    extfan_aliases, uv_aliases
from helpers.extract_data import extract_humidities, extract_temperatures, extract_pump_switch_state,\
    extract_pump_element_switch_states, extract_current_humidity, count_running_coolers
from config import settings
from config.desired_states import desired_temperature_map, COOLER_PRIMARY_THRESHOLD,\
    COOLER_SECONDARY_THRESHOLD, COOLER_FREEZE_DETECTION_ENABLED
from helpers.cooler_balance import get_primary_cooler, rotate_primary_cooler, DEFAULT_STATE_PATH
from helpers.cooler_frozen import check_cooler_frozen, note_meters

logger = logging.getLogger(__name__)

# Nothing heats from here on, whatever the settings or an override say: a slip in the web app, or somebody else in
# control of it, must not cook the plants. The UV lamp keeps its lamp hours.
MAX_HEATING_TEMPERATURE = 30.0

_rotated = False  # the session that just ended has passed the primary role on


def get_balanced_cooler_desired_state(
    max_diff_temp: float,
    current_switch_states: dict,
    state_path: str = DEFAULT_STATE_PATH,
    primary_threshold: float = COOLER_PRIMARY_THRESHOLD,
    secondary_threshold: float = COOLER_SECONDARY_THRESHOLD,
    rotate: bool = True,
) -> dict:
    """Return desired on/off state for each cooler, alternating the primary cooler.

    When light cooling is needed (diff within the primary threshold) only the
    current primary cooler activates.  When heavy cooling is needed (diff at or
    below the secondary threshold) both activate.  Each time a cooling session
    ends the primary role passes to the other cooler, balancing wear; not with
    ``rotate`` off, for when an override and not this function ends sessions.
    """
    global _rotated
    was_cooling = any(current_switch_states.get(alias, False) for alias in cooler_aliases)

    if max_diff_temp > primary_threshold:
        desired = {alias: False for alias in cooler_aliases}
    elif max_diff_temp <= secondary_threshold:
        desired = {alias: True for alias in cooler_aliases}
    else:
        primary = get_primary_cooler(state_path)
        desired = {alias: alias == primary for alias in cooler_aliases}

    is_cooling = any(desired.values())
    if is_cooling or not was_cooling:
        _rotated = False
    elif rotate and not _rotated:
        # Once per session: a cooler that refuses to go off, or isn't heard, looks as if it ran in every cycle
        rotate_primary_cooler(state_path)
        _rotated = True

    return desired


def uv_time_based_on(alias: str, current_datetime: datetime.datetime):
    if alias not in uv_aliases:
        return False
    return settings.active().uv_on(current_datetime)

def ext_fan_state(current_datetime: datetime.datetime, values: dict, thresholds: dict):  
    # Decide based on time
    forced = settings.active().ext_fan_window(current_datetime)
    if forced is not None:
        return forced

    # Decide whether to execute evaporative cooling
    # When should cool and should de-fog
    if values["Temperature"] <= thresholds["Temperature"]\
        and values["Humidity"] <= thresholds["Humidity"]:
        return True
    return False

def apply_plug_overrides(desired: dict, current: settings.Settings, current_datetime: datetime.datetime) -> dict:
    """Replace the desired state of every plug the owner has overridden."""
    result = dict(desired)
    for alias in desired:
        override = current.plug_override(alias, current_datetime)
        if override is not None:
            logger.debug("Override: %s -> %s", alias, override)
            result[alias] = override
    return result


def limit_heating(desired: dict, max_temperature, current_datetime: datetime.datetime) -> dict:
    """Never heat blind or above MAX_HEATING_TEMPERATURE. Comes after the overrides."""
    if max_temperature is not None and max_temperature < MAX_HEATING_TEMPERATURE:
        return desired
    allowed = {alias: desired[alias] and uv_time_based_on(alias, current_datetime) for alias in heater_aliases}
    if any(desired[alias] and not allowed[alias] for alias in heater_aliases):
        logger.debug("Heating not allowed: %s", "no meter" if max_temperature is None else f"{max_temperature} degrees")
    return {**desired, **allowed}


def meters_desired(desired_temperatures: dict, desired_humidity: float, diffs: dict) -> dict:
    return {"v0": {alias: {"Desired": {
        "Temperature": desired_temperatures[alias],
        "Humidity": desired_humidity,
        **({"TemperatureDiff": diffs[alias]} if alias in diffs else {}),
    }} for alias in desired_temperatures}}


def evaluate_desired_cooler_states(current_datetime: datetime.datetime, data):
    current = settings.active()
    # Get Meter Temperature Max Diff
    temperatures = extract_temperatures(data)
    live_meters = [alias for alias, t in temperatures.items() if t is not None]
    # None = blind. No number may stand in for it: with an assumed 15 degrees the heater ran all day and both coolers
    # all night. Blind, only what goes by the clock runs (the lamp and fan hours), and what the owner overrides.
    max_temperature = max((temperatures[alias] for alias in live_meters), default=None)
    temperatures = { alias: temperatures.get(alias, max_temperature) for alias in air_meter_aliases }
    pump_switch_state = extract_pump_switch_state(data)
    pump_element_switch_states = extract_pump_element_switch_states(data)
    air_meter_desired = { alias: math.floor((current.temperature(alias, current_datetime)) * 10.0) / 10.0 for alias in desired_temperature_map.keys()}
    air_meter_desired_diffs = { alias: math.floor((air_meter_desired[alias] - temperatures[alias]) * 10.0) / 10.0 for alias in air_meter_desired.keys() } if live_meters else {}
    pre_max_diff_temp = min(air_meter_desired_diffs.values(), default=None) # Positive = should warm, Negative = should cool
    # A meter without readings borrows the warmest one's. Its own, maybe lower, target must not cool the live meters'
    # spots below theirs, so only live meters ask for cooling. Heating still needs every target to be missed:
    # without the dead meter's, the UV lamp would come on as a heater at night.
    cooling_diff_temp = min([air_meter_desired_diffs[alias] for alias in live_meters], default=math.inf)
    if not live_meters:
        logger.warning("No meter gives readings: no cooling or heating")
    logger.debug("Temperatures: %s, desired_diffs: %s, pre_max_diff_temp: %s", temperatures, air_meter_desired_diffs, pre_max_diff_temp)

    # Detect cooler frozen condition
    frozen_paused = False
    if COOLER_FREEZE_DETECTION_ENABLED:
        note_meters(live_meters)
        frozen_paused = check_cooler_frozen(current_datetime, count_running_coolers(data), max_temperature)
    # The owner can force the same pause. The detector above still runs: it sees the coolers off and starts over.
    thaw_forced = current.thaw_forced(current_datetime)

    if frozen_paused or thaw_forced:
        desired_humidity = current.humidity(current_datetime)
        plug_desired_state = {alias: False for alias in cooler_aliases + heater_aliases + extfan_aliases}
        # The pump stops only after the coolers and heaters, as always: one whose plug refuses would run without flow
        plug_desired_state[pump_alias] = pump_switch_state and any(pump_element_switch_states.values())
        if frozen_paused:
            logger.warning("Cooler frozen: all thermal systems paused for thawing")
        else:
            logger.info("Forced thaw: all thermal systems paused")
        return {
            "cooler_frozen": frozen_paused,
            "thaw_forced": thaw_forced,
            "meters": meters_desired(air_meter_desired, desired_humidity, air_meter_desired_diffs),
            "plugs": {
                "v0": { alias: {"Desired": { "Switch": desired_state } } for alias, desired_state in plug_desired_state.items() }
            }
        }

    # Get Meter Humidity Max Diff
    humidities = extract_humidities(data)
    current_humidity = extract_current_humidity(humidities)
    desired_humidity = current.humidity(current_datetime)
    if current_humidity is None:
        logger.warning("Humidity unavailable, falling back to humidity diff 0")
        max_diff_hum = 0.0 # Fallback: assume humidity is at desired, so ExtFan does not de-fog
    else:
        max_diff_hum = desired_humidity - current_humidity # Positive = should fog, Negative should de-fog
        logger.debug("Humidity: current=%.1f desired=%.1f diff=%.1f", current_humidity, desired_humidity, max_diff_hum)

    # Decide ExtFan state
    input_value = {"Temperature": cooling_diff_temp, "Humidity": max_diff_hum}
    extfan_desired_state = { alias: ext_fan_state(current_datetime, input_value, current.ext_fan) for alias in extfan_aliases}
    extfan_desired_state = apply_plug_overrides(extfan_desired_state, current, current_datetime)
    logger.debug("ExtFan desired: %s", extfan_desired_state)

    # When External fan is on, actual temperature is perceived lower than actual
    # Only apply offset when already in cooling territory to avoid activating
    # coolers when temperature is at or below desired
    ext_fan_is_on = any(extfan_desired_state.values())
    if pre_max_diff_temp is None:
        max_diff_temp = -math.inf # Blind: nothing asks for heat
    else:
        max_diff_temp = pre_max_diff_temp - (1.0 if ext_fan_is_on and pre_max_diff_temp <= current.cooler_primary else 0.0)
    cooling_diff_temp -= 1.0 if ext_fan_is_on and cooling_diff_temp <= current.cooler_primary else 0.0

    # Decide pump-safe Cooler and Heater state
    cooler_overridden = any(current.plug_override(alias, current_datetime) is not None for alias in cooler_aliases)
    cooler_prime_desired_state = get_balanced_cooler_desired_state(
        cooling_diff_temp, pump_element_switch_states,
        primary_threshold=current.cooler_primary, secondary_threshold=current.cooler_secondary,
        rotate=not cooler_overridden)
    heater_prime_desired_state = { alias: max_diff_temp >= current.heater[alias] or uv_time_based_on(alias, current_datetime) for alias in heater_aliases}

    # Override Disable Heater when Ext Fan is on
    if ext_fan_is_on and "N. Heater" in heater_prime_desired_state.keys():
       heater_prime_desired_state["N. Heater"] = False
       logger.debug("Heater override: N. Heater disabled (ExtFan is ON)")
    prime_desired_state = {**cooler_prime_desired_state, **heater_prime_desired_state}
    logger.debug("Cooler desired: %s, Heater desired: %s", cooler_prime_desired_state, heater_prime_desired_state)

    # Overrides go in before the pump is decided, so the interlock below still holds:
    # coolers and heaters run only while the pump does, and the pump stops only after them.
    prime_desired_state = apply_plug_overrides(prime_desired_state, current, current_datetime)
    prime_desired_state = limit_heating(prime_desired_state, max_temperature, current_datetime)
    pump_override = current.plug_override(pump_alias, current_datetime)
    if pump_override is False:
        prime_desired_state = {alias: False for alias in prime_desired_state}

    # Decide Pump
    desired_pump_switch_state = pump_override is True or any(s for s in prime_desired_state.values())
    elements_plug_desired_state = { alias: prime_desired_state[alias] and pump_switch_state for alias in cooler_aliases + heater_aliases}
    pump_plug_desired_state = { pump_alias: desired_pump_switch_state or any(s for s in pump_element_switch_states.values()) }
    plug_desired_state = {**elements_plug_desired_state, **pump_plug_desired_state, **extfan_desired_state}
    logger.debug("Pump desired: %s, all plug desired: %s", desired_pump_switch_state, plug_desired_state)
    return {
        "cooler_frozen": False,
        "thaw_forced": False,
        "meters": meters_desired(air_meter_desired, desired_humidity, air_meter_desired_diffs),
        "plugs": {
            "v0": { alias: {"Desired": { "Switch": desired_state } } for alias, desired_state in plug_desired_state.items() }
        }
    }
