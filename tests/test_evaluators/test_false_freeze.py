"""Cooling must not pause for 90 minutes because of something that isn't frozen coolant."""
import datetime

import pytest

from evaluators import cooler_heater
from evaluators.cooler_heater import evaluate_desired_cooler_states
from helpers import cooler_frozen

START = datetime.datetime(2026, 12, 23, 21, 0)
COOLERS = ("N. Peltier Upper", "N. Peltier Lower")


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    path = str(tmp_path / "frozen.json")
    monkeypatch.setattr(cooler_heater, "note_meters", lambda m: cooler_frozen.note_meters(m, path))
    monkeypatch.setattr(cooler_heater, "check_cooler_frozen", lambda *a: cooler_frozen.check_cooler_frozen(*a, path))
    monkeypatch.setattr(cooler_heater, "rotate_primary_cooler", lambda path: None)
    clock = [0.0]
    monkeypatch.setattr(cooler_frozen.time, "monotonic", lambda: clock[0])

    def look(minutes, meter_1, meter_2, on=COOLERS, invalid=()):
        clock[0] = minutes * 60.0
        meters = {a: {"Valid": t is not None, "Temperature": t, "Humidity": 90}
                  for a, t in (("N. Meter 1", meter_1), ("N. Meter 2", meter_2))}
        plugs = {a: {"Valid": a not in invalid, "Switch": a in on or a == "N. Pump"}
                 for a in (*COOLERS, "N. UV", "N. Heater", "N. Pump", "N. ExtFan")}
        return evaluate_desired_cooler_states(START + datetime.timedelta(minutes=minutes),
                                              {"meters": {"v0": meters}, "plugs": {"v0": plugs}})["cooler_frozen"]
    look.path = path
    return look


def test_a_real_freeze_is_still_found(frozen):
    assert [m for m in range(0, 40) if frozen(m, None, 19.0 + m * 0.05)][:1] == [30]


def test_a_meter_that_comes_back_warmer(frozen):
    for m in range(0, 31):
        assert not frozen(m, None, 19.0 - m * 0.02)
    assert not any(frozen(m, 21.0 - m * 0.02, 18.4) for m in range(31, 90))


def test_after_an_outage(frozen, monkeypatch):
    frozen(0, None, 15.0)
    assert not frozen(360, None, 21.0)
    monkeypatch.setattr(cooler_frozen, "_last_look", None)  # the same after a restart
    assert not frozen(361, None, 23.0)


def test_a_cooler_that_is_not_heard_does_not_count_as_running(frozen):
    assert not any(frozen(m, None, 12.0 + m * 0.02, on=(), invalid=COOLERS) for m in range(0, 200))


def test_losing_every_meter(frozen):
    for m in range(0, 25):
        frozen(m, None, 14.7)
    assert not any(frozen(m, None, None) for m in range(25, 90))


def test_a_running_pause_survives_a_restart_and_lost_meters(frozen, monkeypatch):
    cooler_frozen._save_state(frozen.path, {"frozen_at": START.isoformat()})
    assert frozen(10, None, 19.0)
    monkeypatch.setattr(cooler_frozen, "_last_look", None)
    assert frozen(60, None, None)
    assert not frozen(91, None, 19.0)


def test_a_pause_from_the_future_ends(frozen):
    cooler_frozen._save_state(frozen.path, {"frozen_at": (START + datetime.timedelta(days=300)).isoformat()})
    assert frozen(0, None, 19.0)
    assert not frozen(91, None, 19.0)


@pytest.mark.parametrize("text", ["[]", "null", "{half", '{"frozen_at": "x"}', '{"frozen_at": 5}',
                                  '{"cooling_start_temp": "warm"}'])
def test_a_damaged_file_does_not_stop_the_loop(frozen, text):
    with open(frozen.path, "w") as f:
        f.write(text)
    assert frozen(0, None, 19.0) is False
    assert open(frozen.path + ".bad").read() == text


def test_a_cooler_that_never_goes_off_passes_the_role_on_once(monkeypatch):
    turns = []
    monkeypatch.setattr(cooler_heater, "rotate_primary_cooler", lambda path: turns.append(1))
    states = {COOLERS[0]: True, COOLERS[1]: False}
    for _ in range(5):
        cooler_heater.get_balanced_cooler_desired_state(5.0, states)
    assert len(turns) == 1
    cooler_heater.get_balanced_cooler_desired_state(-5.0, states)
    cooler_heater.get_balanced_cooler_desired_state(5.0, states)
    assert len(turns) == 2
