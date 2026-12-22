"""Runtime settings: what the owner can change from the web app on the Mac.

The settings are one JSON document (the Mac server's src/settings.mjs checks the same rules). The Pi
pulls it (drivers/mac_client.py), checks it here, and keeps the last good copy in data/settings.json.
Without a good copy it runs on ``factory_default()``, which is built from config/desired_states.py.

Nothing from the Mac is trusted: every value has to fit the ranges below, or the whole document is
refused and the previous settings stay. The pump interlock and the cooler-freeze pause live in the
evaluators and can't be switched off from here.
"""
import datetime
import json
import logging
import os

from config import desired_states as factory
from config.paths import DATA_DIR

logger = logging.getLogger(__name__)

SCHEMA = 1
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")

TEMPERATURE_RANGE = (5.0, 30.0)
HUMIDITY_RANGE = (0.0, 100.0)
MIN_POINTS = 2  # interpolation needs a start and an end
MAX_POINTS = 96
MAX_WINDOWS = 24
MAX_OVERRIDES = 20
MAX_SHIFT = {"temperature": 5.0, "humidity": 30.0}
# An override or maintenance window always ends by itself, at most this far ahead.
MAX_AHEAD = datetime.timedelta(hours=24, minutes=5)


class SettingsError(ValueError):
    """The document breaks a rule; the message starts with the field that does."""


class TooFarAhead(SettingsError):
    """An end more than a day away. Perhaps it's this Pi's clock that is behind, so it is worth asking again."""


def _hhmm(t):
    return t.strftime("%H:%M")


def factory_default():
    """The document that makes exactly the decisions of config/desired_states.py."""
    fan = factory.ext_fan_diff_thresholds["N. ExtFan"]
    return {
        "schema": SCHEMA,
        "temperature": {alias: [[_hhmm(t), v] for t, v in points]
                        for alias, points in factory.desired_temperature_map.items()},
        "humidity": [[_hhmm(t), v] for t, v in factory.desired_min_humidity_map],
        "cooler": {"primary": factory.COOLER_PRIMARY_THRESHOLD, "secondary": factory.COOLER_SECONDARY_THRESHOLD},
        "heater": dict(factory.heater_active_diff_thresholds),
        "uv": {"from": factory.UV_HOURS[0], "to": factory.UV_HOURS[1]},
        "extfan": {
            "temperature": fan["Temperature"],
            "humidity": fan["Humidity"],
            "windows": [{"from": a, "to": b, "on": on} for a, b, on in factory.EXT_FAN_WINDOWS],
        },
        "overrides": [],
        "maintenance_until": None,
    }


# ── Checks ──────────────────────────────────────────────────────────────────

def _fail(field, why):
    raise SettingsError(f"{field}: {why}")


def _keys(value, field, keys):
    if not isinstance(value, dict):
        _fail(field, "must be an object")
    if set(value) != set(keys):
        _fail(field, "must have exactly " + ", ".join(sorted(keys)))
    return value


def _number(value, field, low, high):
    # `not low <= value <= high` also refuses NaN
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        _fail(field, f"must be a number from {low} to {high}")
    return value


def _seconds(value, field, allow_24=False):
    """'HH:MM' as seconds since midnight."""
    if isinstance(value, str) and len(value) == 5 and value[2] == ":" \
            and value[:2].isascii() and value[:2].isdigit() and value[3:].isascii() and value[3:].isdigit():
        h, m = int(value[:2]), int(value[3:])
        if (h < 24 and m < 60) or (allow_24 and h == 24 and m == 0):
            return h * 3600 + m * 60
    return _fail(field, "must be a time as HH:MM")


def _points(value, field, value_range):
    if not isinstance(value, list) or not MIN_POINTS <= len(value) <= MAX_POINTS:
        _fail(field, f"must have {MIN_POINTS} to {MAX_POINTS} points")
    points = []
    for i, p in enumerate(value):
        where = f"{field}[{i}]"
        if not isinstance(p, list) or len(p) != 2:
            _fail(where, "must be [time, value]")
        s = _seconds(p[0], where)
        if points and s <= factory.to_second_stamp(points[-1][0]):
            _fail(where, "times must be in order, without repeats")
        points.append((datetime.time(s // 3600, s % 3600 // 60), _number(p[1], where, *value_range)))
    return points


def _until(value, field):
    """An ISO time with an offset, as naive local time (what the control loop uses)."""
    try:
        t = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return _fail(field, "must be an ISO time")
    if t.tzinfo is None:
        _fail(field, "must have an offset")
    try:
        return t.astimezone().replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):  # the year 1, or 9999
        return _fail(field, "must be an ISO time")


def _override(o, field):
    if not isinstance(o, dict):
        _fail(field, "must be an object")
    if o.get("type") == "plug":
        _keys(o, field, ["id", "type", "target", "on", "until"])
        if o["target"] not in factory.PLUG_TASK_PRIORITY:
            _fail(f"{field}.target", "is not a plug the Pi controls")
        if not isinstance(o["on"], bool):
            _fail(f"{field}.on", "must be true or false")
    elif o.get("type") == "shift":
        _keys(o, field, ["id", "type", "target", "delta", "until"])
        if o["target"] not in MAX_SHIFT:
            _fail(f"{field}.target", "must be temperature or humidity")
        _number(o["delta"], f"{field}.delta", -MAX_SHIFT[o["target"]], MAX_SHIFT[o["target"]])
    elif o.get("type") == "thaw":
        _keys(o, field, ["id", "type", "target", "until"])
        if o["target"] != "cooling":
            _fail(f"{field}.target", "must be cooling")
    else:
        _fail(f"{field}.type", "must be plug, shift or thaw")
    if not isinstance(o["id"], str) or not 1 <= len(o["id"]) <= 64:
        _fail(f"{field}.id", "must be a short string")
    return {**o, "until": _until(o["until"], f"{field}.until")}


class Settings:
    """A checked settings document, ready for the evaluators."""

    def __init__(self, doc, version=0):
        _keys(doc, "settings", ["schema", "temperature", "humidity", "cooler", "heater", "uv", "extfan",
                                "overrides", "maintenance_until"])
        if doc["schema"] != SCHEMA or isinstance(doc["schema"], bool):
            _fail("schema", f"must be {SCHEMA}")
        self.version = version

        temperature = _keys(doc["temperature"], "temperature", factory.desired_temperature_map)
        self._temperature = {a: _points(p, f"temperature.{a}", TEMPERATURE_RANGE) for a, p in temperature.items()}
        self._humidity = _points(doc["humidity"], "humidity", HUMIDITY_RANGE)

        cooler = _keys(doc["cooler"], "cooler", ["primary", "secondary"])
        self.cooler_primary = _number(cooler["primary"], "cooler.primary", -5, 2)
        self.cooler_secondary = _number(cooler["secondary"], "cooler.secondary", -5, 2)
        if self.cooler_secondary > self.cooler_primary:
            _fail("cooler.secondary", "must not be above cooler.primary")

        heater = _keys(doc["heater"], "heater", factory.heater_active_diff_thresholds)
        self.heater = {a: _number(v, f"heater.{a}", -5, 10) for a, v in heater.items()}
        for alias, v in self.heater.items():
            if v <= self.cooler_primary:
                _fail(f"heater.{alias}", "must be above cooler.primary, or heating and cooling would run together")

        uv = _keys(doc["uv"], "uv", ["from", "to"])
        self._uv = (_seconds(uv["from"], "uv.from"), _seconds(uv["to"], "uv.to", allow_24=True))
        if self._uv[0] > self._uv[1]:
            _fail("uv.to", "must not be before uv.from")

        fan = _keys(doc["extfan"], "extfan", ["temperature", "humidity", "windows"])
        self.ext_fan = {
            "Temperature": _number(fan["temperature"], "extfan.temperature", -20, 0),
            "Humidity": _number(fan["humidity"], "extfan.humidity", -100, 0),
        }
        if not isinstance(fan["windows"], list) or len(fan["windows"]) > MAX_WINDOWS:
            _fail("extfan.windows", f"must be a list of at most {MAX_WINDOWS}")
        self._fan_windows = []
        for i, w in enumerate(fan["windows"]):
            where = f"extfan.windows[{i}]"
            _keys(w, where, ["from", "to", "on"])
            a, b = _seconds(w["from"], f"{where}.from"), _seconds(w["to"], f"{where}.to", allow_24=True)
            if a >= b:
                _fail(f"{where}.to", "must be after from")
            if self._fan_windows and a < self._fan_windows[-1][1]:
                _fail(where, "windows must be in order, without overlaps")
            if not isinstance(w["on"], bool):
                _fail(f"{where}.on", "must be true or false")
            self._fan_windows.append((a, b, w["on"]))

        if not isinstance(doc["overrides"], list) or len(doc["overrides"]) > MAX_OVERRIDES:
            _fail("overrides", f"must be a list of at most {MAX_OVERRIDES}")
        self._overrides = [_override(o, f"overrides[{i}]") for i, o in enumerate(doc["overrides"])]
        m = doc["maintenance_until"]
        self._maintenance_until = None if m is None else _until(m, "maintenance_until")

    def check_ahead(self, now):
        """For a new document. One further ahead would start by itself later, when nobody expects or announces it.

        Not for the saved copy: after an outage the Pi's clock may be hours behind."""
        ends = [(f"overrides[{i}].until", o["until"]) for i, o in enumerate(self._overrides)]
        for field, end in [*ends, ("maintenance_until", self._maintenance_until)]:
            if end is not None and end > now + MAX_AHEAD:
                raise TooFarAhead(f"{field}: must be within 24 hours")

    # ── What the evaluators ask ─────────────────────────────────────────────

    def _active_overrides(self, kind, target, now):
        return [o for o in self._overrides
                if o["type"] == kind and o["target"] == target and now < o["until"] <= now + MAX_AHEAD]

    def _shift(self, target, value, value_range, now):
        shifts = self._active_overrides("shift", target, now)
        if not shifts:
            return value
        return min(max(value + shifts[-1]["delta"], value_range[0]), value_range[1])

    def temperature(self, alias, now):
        return self._shift("temperature", factory.interpolate(self._temperature[alias], now.time()), TEMPERATURE_RANGE, now)

    def humidity(self, now):
        return self._shift("humidity", factory.interpolate(self._humidity, now.time()), HUMIDITY_RANGE, now)

    def uv_on(self, now):
        return self._uv[0] <= factory.to_second_stamp(now.time()) < self._uv[1]

    def ext_fan_window(self, now):
        """True or False inside a window that forces the fan on or off, None outside all of them."""
        s = factory.to_second_stamp(now.time())
        return next((on for a, b, on in self._fan_windows if a <= s < b), None)

    def plug_override(self, alias, now):
        """True or False while the plug is overridden, else None. The newest override wins."""
        found = self._active_overrides("plug", alias, now)
        return found[-1]["on"] if found else None

    def thaw_forced(self, now):
        """True while the owner has the thermal plugs paused so that frozen coolant can thaw."""
        return bool(self._active_overrides("thaw", "cooling", now))

    @property
    def maintenance_until(self):
        return self._maintenance_until

    def in_maintenance(self, now):
        return self._maintenance_until is not None and now < self._maintenance_until <= now + MAX_AHEAD


# ── The settings in use ─────────────────────────────────────────────────────

_active = Settings(factory_default())


def active():
    return _active


def apply(doc, version):
    """Check a document and use it from the next cycle on. Raises SettingsError and changes nothing if it's bad."""
    global _active
    checked = Settings(doc, version)
    _active = checked
    return checked


def save(doc, version, path=None):
    path = path or SETTINGS_PATH
    tmp = path + ".new"
    with open(tmp, "w") as f:
        json.dump({"version": version, "settings": doc}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read(path):
    """The saved copy as Settings, or None when there is none or it's damaged."""
    try:
        with open(path or SETTINGS_PATH) as f:
            saved = json.load(f)
        return Settings(saved["settings"], saved["version"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        logger.error("Saved settings can't be used: %s", e)
        return None


def load_saved(path=None):
    """Use the last good copy from the SD card, if there is one."""
    global _active
    saved = _read(path)
    if saved is not None:
        _active = saved
        logger.info("Using saved settings v%s", saved.version)
    return _active


def maintenance_now(now=None, path=None):
    """For healthcheck and auto_update, which run as their own processes."""
    saved = _read(path)
    return saved is not None and saved.in_maintenance(now or datetime.datetime.now())
