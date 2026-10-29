import json
import os
import datetime
import logging

logger = logging.getLogger(__name__)

DEFAULT_STATE_PATH = os.path.join("data", "room_guard_state.json")

# In backup mode the Peltiers dump their heat into the room.  With poor
# ventilation the room warms up and the enclosure gains it back, so cooling
# makes things worse.  Stop when the room has warmed this much since the
# cooling session started, then wait before trying again.
ROOM_RISE_LIMIT = 1.0      # °C above the room temperature at session start
ROOM_PAUSE_MINUTES = 30


def _load_state(state_path: str) -> dict:
    try:
        with open(state_path, "r") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(state_path: str, state: dict) -> None:
    try:
        directory = os.path.dirname(state_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(state_path, "w") as f:
            json.dump(state, f)
    except OSError:
        logger.warning("Failed to save room guard state to %s", state_path)


def check_room_guard(
    current_datetime: datetime.datetime,
    cooling_requested: bool,
    room_temperature,
    state_path: str = DEFAULT_STATE_PATH,
) -> bool:
    """Return whether backup-mode cooling may run, given the room temperature.

    ``room_temperature`` is None when the room meter is missing, stale or out
    of battery.  The guard then steps aside and cooling follows the
    temperature rule alone, so a dead room meter can never stop cooling.
    """
    state = _load_state(state_path)

    paused_until = state.get("paused_until")
    if paused_until:
        if current_datetime < datetime.datetime.fromisoformat(paused_until):
            logger.info("Room guard: cooling paused until %s", paused_until)
            return False
        logger.info("Room guard: pause over, cooling allowed again")
        state = {}
        _save_state(state_path, state)

    if not cooling_requested:
        if state:
            _save_state(state_path, {})
        return False

    if room_temperature is None:
        logger.debug("Room guard: no room temperature, not limiting cooling")
        return True

    start = state.get("session_start_room")
    if start is None:
        _save_state(state_path, {"session_start_room": room_temperature})
        return True

    if room_temperature - start >= ROOM_RISE_LIMIT:
        resume = current_datetime + datetime.timedelta(minutes=ROOM_PAUSE_MINUTES)
        logger.warning(
            "Room guard: room warmed %.1f -> %.1f while cooling, pausing cooling for %d min",
            start, room_temperature, ROOM_PAUSE_MINUTES,
        )
        _save_state(state_path, {"paused_until": resume.isoformat()})
        return False
    return True
