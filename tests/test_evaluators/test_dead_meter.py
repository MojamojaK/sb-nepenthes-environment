"""A meter without readings must neither cool nor heat the other one's spot by its own target."""
import datetime

import pytest

from evaluators import cooler_heater
from evaluators.cooler_heater import evaluate_desired_cooler_states

COOLERS = ("N. Peltier Upper", "N. Peltier Lower")


@pytest.fixture(autouse=True)
def quiet_state(monkeypatch, tmp_path):
    monkeypatch.setattr(cooler_heater, "check_cooler_frozen", lambda *a: False)
    monkeypatch.setattr(cooler_heater, "get_primary_cooler", lambda path: COOLERS[0])
    monkeypatch.setattr(cooler_heater, "rotate_primary_cooler", lambda path: None)


def desired(hour, minute, meter_1, meter_2, humidity=97):
    meters = {alias: {"Valid": t is not None, **({} if t is None else {"Temperature": t, "Humidity": humidity})}
              for alias, t in (("N. Meter 1", meter_1), ("N. Meter 2", meter_2))}
    plugs = {alias: {"Valid": True, "Switch": alias == "N. Pump", "Power": 0.0}
             for alias in (*COOLERS, "N. UV", "N. Heater", "N. ExtFan", "N. Pump")}
    result = evaluate_desired_cooler_states(datetime.datetime(2026, 12, 22, hour, minute),
                                            {"meters": {"v0": meters}, "plugs": {"v0": plugs}})
    return {alias for alias, p in result["plugs"]["v0"].items() if p["Desired"]["Switch"]} - {"N. Pump"}


def test_the_evening_of_2026_12_22():
    """Meter 1 dead (target 15.2), Meter 2 at 15.2 with a target of 18.6: nothing to cool."""
    assert desired(19, 25, None, 15.2) == set()


def test_the_live_meter_still_cools():
    assert desired(19, 25, None, 18.6) == {COOLERS[0]}
    assert desired(19, 25, None, 20.0) == set(COOLERS)


def test_the_same_with_the_other_meter_dead():
    assert desired(19, 25, 15.2, None) == {COOLERS[0]}


def test_two_live_meters_as_before():
    assert desired(19, 25, 15.2, 15.2) == {COOLERS[0]}
    assert desired(19, 25, 14.9, 15.2) == set()


def test_the_uv_lamp_does_not_heat_at_night():
    """Meter 2 is 2 degrees under its target, but not under the dead Meter 1's: today's rule for heating stays."""
    assert desired(23, 0, None, 13.0) == set()
    assert "N. UV" in desired(23, 0, None, 12.0)  # under both


@pytest.mark.parametrize("hour", range(24))
def test_without_any_meter_nothing_cools_or_heats(hour):
    """An assumed 15 degrees ran the heater all day and both coolers all night. Only what goes by the clock runs."""
    on = desired(hour, 20, None, None)
    assert on <= {"N. UV", "N. ExtFan"}
    assert ("N. UV" in on) == (6 <= hour < 13)


def test_no_target_difference_is_made_up_without_a_meter():
    meters = {a: {"Valid": False} for a in ("N. Meter 1", "N. Meter 2")}
    result = evaluate_desired_cooler_states(datetime.datetime(2026, 12, 22, 12), {"meters": {"v0": meters}})
    assert "TemperatureDiff" not in result["meters"]["v0"]["N. Meter 1"]["Desired"]
