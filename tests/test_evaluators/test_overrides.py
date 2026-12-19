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
    assert calculate_desired_fogger_state(NOW, d) is False
