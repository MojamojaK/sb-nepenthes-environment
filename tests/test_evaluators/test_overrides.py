"""Overrides from the web app, and the protections they must not get past."""
import datetime
from unittest.mock import patch

import pytest

from config import settings
from config.device_aliases import cooler_aliases, heater_aliases, pump_alias
from evaluators.cooler_heater import evaluate_desired_cooler_states
from evaluators.fogger import calculate_desired_fogger_state

NOW = datetime.datetime(2026, 12, 19, 20, 0)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = settings._active
    yield
    settings._active = before


def override(*overrides):
    doc = settings.factory_default()
    end = (NOW + datetime.timedelta(hours=1)).astimezone().isoformat()
    doc["overrides"] = [{"id": str(i), "type": "plug", "until": end, "target": t, "on": on} for i, (t, on) in enumerate(overrides)]
    settings.apply(doc, 1)


def data(temperature=17.5, on=()):
    aliases = cooler_aliases + heater_aliases + [pump_alias, "N. ExtFan", "N. Fogger"]
    return {
        "meters": {"v0": {a: {"Valid": True, "Temperature": temperature, "Humidity": 90} for a in ("N. Meter 1", "N. Meter 2")}},
        "plugs": {"v0": {a: {"Valid": True, "Switch": a in on, "Power": 5.0} for a in aliases}},
    }


def desired(d):
    result = evaluate_desired_cooler_states(NOW, d)["plugs"]["v0"]
    return {a: p["Desired"]["Switch"] for a, p in result.items()}


def test_forced_heater_waits_for_the_pump():
    override(("N. Heater", True))
    first = desired(data(on=()))
    assert first[pump_alias] is True and first["N. Heater"] is False
    assert desired(data(on=(pump_alias,)))["N. Heater"] is True


def test_forced_off_cooler_stays_off_when_hot():
    override(("N. Peltier Upper", False))
    result = desired(data(temperature=28, on=(pump_alias,)))
    assert result["N. Peltier Upper"] is False and result["N. Peltier Lower"] is True


def test_pump_forced_off_stops_the_elements_first():
    override((pump_alias, False))
    running = desired(data(temperature=28, on=(pump_alias, *cooler_aliases)))
    assert not any(running[a] for a in cooler_aliases + heater_aliases)
    assert running[pump_alias] is True
    assert desired(data(temperature=28, on=(pump_alias,)))[pump_alias] is False


def test_freeze_pause_beats_overrides():
    override(("N. Peltier Upper", True), ("N. Heater", True), (pump_alias, True))
    with patch("evaluators.cooler_heater.check_cooler_frozen", return_value=True):
        assert not any(desired(data(on=(pump_alias,))).values())


def thaw(*others, hours=1):
    doc = settings.factory_default()
    end = lambda h: (NOW + datetime.timedelta(hours=h)).astimezone().isoformat()
    doc["overrides"] = [{"id": "t", "type": "thaw", "target": "cooling", "until": end(hours)}]
    doc["overrides"] += [{"id": str(i), "type": "plug", "until": end(1), "target": t, "on": on} for i, (t, on) in enumerate(others)]
    doc["maintenance_until"] = end(1)
    settings.apply(doc, 2)


def test_forced_thaw_gives_what_a_detected_freeze_gives():
    hot = data(temperature=28, on=(pump_alias, *cooler_aliases))
    settings.apply(settings.factory_default(), 1)
    with patch("evaluators.cooler_heater.check_cooler_frozen", return_value=True):
        detected = evaluate_desired_cooler_states(NOW, hot)
    thaw()
    with patch("evaluators.cooler_heater.check_cooler_frozen", return_value=False) as detector:
        forced = evaluate_desired_cooler_states(NOW, hot)
        detector.assert_called_once()  # it goes on as usual
    assert {a for a, p in forced["plugs"]["v0"].items() if p["Desired"]["Switch"]} == {pump_alias}  # still cooling
    assert (detected.pop("cooler_frozen"), detected.pop("thaw_forced")) == (True, False)
    assert (forced.pop("cooler_frozen"), forced.pop("thaw_forced")) == (False, True)
    assert forced == detected


def test_forced_thaw_beats_plug_overrides():
    thaw(("N. Peltier Upper", True), ("N. Heater", True), (pump_alias, True), ("N. ExtFan", True))
    assert not any(desired(data(on=(pump_alias,))).values())


def test_cooling_resumes_when_the_thaw_ends_or_is_removed():
    hot = data(temperature=28, on=(pump_alias,))
    thaw(hours=0)
    assert evaluate_desired_cooler_states(NOW, hot)["thaw_forced"] is False
    thaw()
    settings.apply(settings.factory_default(), 3)
    assert all(desired(hot)[a] for a in cooler_aliases)


def test_a_forced_cooler_does_not_rotate_the_primary_every_cycle():
    override(("N. Peltier Upper", True))
    with patch("evaluators.cooler_heater.rotate_primary_cooler") as rotate:
        desired(data(temperature=10, on=(pump_alias, "N. Peltier Upper")))
        rotate.assert_not_called()


def test_fogger_override_keeps_the_power_check():
    d = data(on=("N. Fogger",))
    override(("N. Fogger", False))
    d["meters"]["v0"]["N. Meter 1"]["Humidity"] = 10
    assert calculate_desired_fogger_state(NOW, d) is False
    override(("N. Fogger", True))
    assert calculate_desired_fogger_state(NOW, d) is True
    d["plugs"]["v0"]["N. Fogger"]["Power"] = 0.0
    with patch("evaluators.fogger.NO_POWER_FOR", 0):
        assert calculate_desired_fogger_state(NOW, d) is False


@pytest.mark.parametrize("frozen", [True, False])
def test_the_pump_outlasts_a_cooler_in_a_pause_too(frozen):
    """A cooler whose plug refuses would otherwise run without flow."""
    if not frozen:
        thaw()
    with patch("evaluators.cooler_heater.check_cooler_frozen", return_value=frozen):
        assert desired(data(on=(pump_alias, "N. Peltier Upper")))[pump_alias] is True
        assert desired(data(on=(pump_alias,)))[pump_alias] is False
        assert desired(data(on=("N. Peltier Upper",)))[pump_alias] is False  # a pause never starts it


def test_nothing_heats_above_the_limit_or_blind():
    override(("N. Heater", True), ("N. UV", True))
    assert desired(data(temperature=29.9, on=(pump_alias,)))["N. Heater"] is True
    for d in (data(temperature=30.0, on=(pump_alias,)), data(on=(pump_alias,))):
        if d["meters"]["v0"]["N. Meter 1"]["Temperature"] < 30:
            d["meters"]["v0"] = {a: {"Valid": False} for a in d["meters"]["v0"]}
        result = desired(d)
        assert result["N. Heater"] is False and result["N. UV"] is False


def test_the_lamp_keeps_its_hours_above_the_limit():
    result = evaluate_desired_cooler_states(NOW.replace(hour=10), data(temperature=31, on=(pump_alias,)))
    assert result["plugs"]["v0"]["N. UV"]["Desired"]["Switch"] is True
