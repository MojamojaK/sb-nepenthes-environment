import datetime
import json

import pytest

from evaluators import heartbeat
from executors import desired_states
from helpers import plug_refusals, security_alerts

UPPER, LOWER, FOGGER = "N. Peltier Upper", "N. Peltier Lower", "N. Fogger"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(plug_refusals, "time", c)
    return c


@pytest.fixture
def boot(monkeypatch, tmp_path):
    path = tmp_path / "boot_id"
    path.write_text("first\n")
    monkeypatch.setattr(plug_refusals, "BOOT_ID_PATH", str(path))
    return path


@pytest.fixture
def notices(monkeypatch):
    sent = []
    monkeypatch.setattr(security_alerts, "record", lambda kind, detail, alert=True: sent.append((kind, detail)))
    return sent


def restart(monkeypatch):
    monkeypatch.setattr(plug_refusals, "_refusals", None)


def test_backs_off(clock, boot, notices):
    waits = []
    for _ in range(8):
        assert plug_refusals.may_try(UPPER, True)
        plug_refusals.note(UPPER, True, False)
        start = clock.now
        while not plug_refusals.may_try(UPPER, True):
            clock.now += 1
        waits.append(clock.now - start)
    assert waits == [0, 0, 30, 60, 120, 300, 300, 300]


def test_the_opposite_command_is_tried_at_once(clock, boot, notices):
    for _ in range(4):
        plug_refusals.note(UPPER, True, False)
    assert not plug_refusals.may_try(UPPER, True)
    assert plug_refusals.may_try(UPPER, False)
    plug_refusals.note(UPPER, False, False)
    assert plug_refusals.may_try(UPPER, False)  # backs off from the start again


def test_tells_once_after_two_minutes_and_when_it_answers(clock, boot, notices):
    plug_refusals.note(UPPER, False, False)
    assert notices == []
    clock.now += 120
    plug_refusals.note(UPPER, False, False)
    plug_refusals.note(UPPER, False, False)
    assert [k for k, _ in notices] == ["plug.refused"]
    assert UPPER in notices[0][1] and "should be off and seems to stay ON" in notices[0][1]
    assert security_alerts.clean(notices[0][1]) == notices[0][1]  # nothing cut off or replaced
    plug_refusals.note(UPPER, False, True)
    assert notices[1:] == [("plug.answers", f"{UPPER} can be switched again")]


def test_a_short_refusal_tells_nobody(clock, boot, notices):
    plug_refusals.note(UPPER, True, False)
    plug_refusals.note(UPPER, True, True)
    assert notices == []


def test_tells_again_after_six_hours(clock, boot, notices):
    plug_refusals.note(UPPER, True, False)
    clock.now += 120
    plug_refusals.note(UPPER, True, False)
    plug_refusals._refusals[UPPER]["told"] -= datetime.timedelta(hours=6)
    plug_refusals.note(UPPER, True, False)
    assert [k for k, _ in notices] == ["plug.refused"] * 2


def test_no_failures_never_block(clock, boot):
    assert not plug_refusals.blocks_heartbeat([])


def test_an_unknown_failure_blocks(clock, boot):
    assert plug_refusals.blocks_heartbeat([UPPER])


def test_another_plug_that_works_clears_the_adapter(clock, boot, notices):
    plug_refusals.note(UPPER, True, False)
    assert plug_refusals.blocks_heartbeat([UPPER])
    plug_refusals.note(FOGGER, True, True)
    assert not plug_refusals.blocks_heartbeat([UPPER])


def test_a_success_before_the_refusal_proves_nothing(clock, boot, notices):
    plug_refusals.note(FOGGER, True, True)
    plug_refusals.note(UPPER, True, False)
    assert plug_refusals.blocks_heartbeat([UPPER])


def test_one_plug_gets_one_reboot(clock, boot, notices, monkeypatch):
    plug_refusals.note(UPPER, True, False)
    assert plug_refusals.blocks_heartbeat([UPPER])
    boot.write_text("second\n")
    restart(monkeypatch)
    plug_refusals.note(UPPER, True, False)
    assert not plug_refusals.blocks_heartbeat([UPPER])


def test_a_restart_without_reboot_still_blocks(clock, boot, notices, monkeypatch):
    plug_refusals.note(UPPER, True, False)
    restart(monkeypatch)
    plug_refusals.note(UPPER, True, False)
    assert plug_refusals.blocks_heartbeat([UPPER])


def test_one_plug_stops_blocking_when_no_reboot_comes(clock, boot, notices):
    plug_refusals.note(UPPER, True, False)
    clock.now += 599
    assert plug_refusals.blocks_heartbeat([UPPER])
    clock.now += 1
    assert not plug_refusals.blocks_heartbeat([UPPER])


def test_two_plugs_keep_blocking_also_after_a_reboot(clock, boot, notices, monkeypatch):
    for alias in (UPPER, LOWER):
        plug_refusals.note(alias, True, False)
    boot.write_text("second\n")
    restart(monkeypatch)
    for alias in (UPPER, LOWER):
        plug_refusals.note(alias, True, False)
    clock.now += 100_000
    assert plug_refusals.blocks_heartbeat([UPPER, LOWER])


def test_two_plugs_block_together_on_the_same_boot(clock, boot, notices):
    for alias in (UPPER, LOWER):
        plug_refusals.note(alias, True, False)
    assert plug_refusals.blocks_heartbeat([UPPER, LOWER])


def test_an_adapter_that_sticks_later_still_blocks(clock, boot, notices):
    plug_refusals.note(UPPER, True, False)
    plug_refusals.note(FOGGER, True, True)
    plug_refusals.note(LOWER, True, False)
    assert plug_refusals.blocks_heartbeat([UPPER, LOWER])


def test_the_alert_is_not_repeated_after_a_reboot(clock, boot, notices, monkeypatch):
    plug_refusals.note(UPPER, True, False)
    clock.now += 120
    plug_refusals.note(UPPER, True, False)
    restart(monkeypatch)
    plug_refusals.note(UPPER, True, False)
    clock.now += 120
    plug_refusals.note(UPPER, True, False)
    assert [k for k, _ in notices] == ["plug.refused"]


def test_an_old_refusal_is_forgotten(clock, boot, plug_refusals_state):
    old = (datetime.datetime.now() - datetime.timedelta(hours=25)).isoformat()
    plug_refusals_state.write_text(json.dumps({UPPER: {"on": True, "since": old, "boot": "x", "told": None}}))
    assert plug_refusals._load() == {}


@pytest.mark.parametrize("text", ["{half", "[]", '{"a": {}}', '{"a": 1}'])
def test_a_damaged_file_is_ignored(clock, boot, plug_refusals_state, text):
    plug_refusals_state.write_text(text)
    assert plug_refusals.may_try(UPPER, True)


def test_a_full_card_does_not_stop_the_loop(clock, boot, notices, monkeypatch, tmp_path):
    monkeypatch.setattr(plug_refusals, "STATE_PATH", str(tmp_path / "missing" / "x.json"))
    plug_refusals.note(UPPER, True, False)
    assert not plug_refusals.blocks_heartbeat([]) and plug_refusals.blocks_heartbeat([UPPER])


def test_no_boot_id(clock, monkeypatch, tmp_path):
    monkeypatch.setattr(plug_refusals, "BOOT_ID_PATH", str(tmp_path / "missing"))
    assert plug_refusals._boot_id() is None


def test_the_evening_of_2026_12_22(clock, boot, notices, monkeypatch):
    """N. Peltier Upper refuses; the fogger is switched meanwhile. Everything else runs on, without a reboot."""
    tries = []

    def switch(mac, operation):
        tries.append(mac)
        return (False, "0000") if mac == "upper" else (True, "0180")

    monkeypatch.setattr(desired_states, "switchbotplugmini", switch)
    monkeypatch.setattr(desired_states.time, "sleep", lambda s: None)
    monkeypatch.setattr(plug_refusals, "time", clock)
    beats = []
    for cycle in range(180):  # half an hour, 10 s a cycle
        plugs = {
            UPPER: {"MacAddress": "upper", "Switch": False, "Desired": {"Switch": True}, "Valid": True},
            FOGGER: {"MacAddress": "fogger", "Switch": cycle != 1, "Desired": {"Switch": True}, "Valid": True},
        }
        result = desired_states.task({"plugs": {"v0": plugs}})
        for alias, r in result.get("plugs", {}).get("v0", {}).items():
            plugs[alias].update(r)
        assert plugs[UPPER]["ToggleResult"] is False
        beats.append(heartbeat.task({"meters": {"v0": {"M": {"Valid": True}}}, "plugs": {"v0": plugs}})["should_heartbeat"])
        clock.now += 10
    assert beats == [False] + [True] * 179
    assert tries.count("upper") < 15
    assert [k for k, _ in notices] == ["plug.refused"]


def plugs(alias, switch, wish, advert=0, valid=True):
    return {"plugs": {"v0": {alias: {"MacAddress": "AA:BB:CC:DD:EE:FF", "Switch": switch, "Valid": valid,
                                     "Datetime": advert, "Desired": {"Switch": wish}}}}}


@pytest.fixture
def driver(monkeypatch, clock):
    answers = {"value": (False, "0000"), "calls": []}
    def switch(mac, operation):
        answers["calls"].append(operation)
        if isinstance(answers["value"], Exception):
            raise answers["value"]
        return answers["value"]
    monkeypatch.setattr(desired_states, "switchbotplugmini", switch)
    monkeypatch.setattr(desired_states.events, "record", lambda *a: None)
    monkeypatch.setattr(desired_states, "time", clock)
    clock.sleep = lambda s: None
    return answers


def test_an_old_failure_does_not_hide_a_new_one(clock, boot, notices, driver):
    desired_states.task(plugs(UPPER, False, True))
    desired_states.task(plugs(UPPER, False, False))    # no longer wanted
    clock.now += 30 * 3600
    desired_states.task(plugs(UPPER, False, True))
    assert notices == []                               # new, so it isn't told before two minutes have passed
    assert plug_refusals.blocks_heartbeat([UPPER])     # and may be a stuck adapter


def test_a_wish_that_comes_back_soon_starts_the_two_minutes_again(clock, boot, notices, driver):
    desired_states.task(plugs(UPPER, False, True))
    desired_states.task(plugs(UPPER, False, False))
    desired_states.task(plugs(UPPER, False, False))
    clock.now += 600
    assert plug_refusals.may_try(UPPER, True)
    desired_states.task(plugs(UPPER, False, True))
    assert notices == [] and plug_refusals.blocks_heartbeat([UPPER])


def test_a_plug_that_did_it_after_all_is_forgiven(clock, boot, notices, driver):
    for _ in range(2):
        desired_states.task(plugs(UPPER, False, True))
        clock.now += 120
    desired_states.task(plugs(UPPER, False, True))
    desired_states.task(plugs(UPPER, True, True, valid=False))
    assert [k for k, _ in notices] == ["plug.refused"]  # an old advert proves nothing
    desired_states.task(plugs(UPPER, True, True))
    assert [k for k, _ in notices] == ["plug.refused", "plug.answers"]
    desired_states.task(plugs(LOWER, False, True))
    driver["value"] = (False, "0002")
    desired_states.task(plugs(UPPER, False, True))
    desired_states.task(plugs(UPPER, True, True))       # short and untold: silence
    assert len(notices) == 2


def test_a_plug_that_says_yes_and_does_nothing_is_told(clock, boot, notices, driver):
    driver["value"] = (True, "0180")
    for i in range(60):
        result = desired_states.task(plugs(UPPER, False, True, advert=i))
        failing = [a for a, p in result.get("plugs", {}).get("v0", {}).items() if not p["ToggleResult"]]
        assert not plug_refusals.blocks_heartbeat(failing)  # Bluetooth works: no reason to reboot
        clock.now += 10
    assert [k for k, _ in notices] == ["plug.refused"]


def test_an_unheard_plug_is_not_accused_of_ignoring(clock, boot, notices, driver):
    driver["value"] = (True, "0180")
    for _ in range(60):
        desired_states.task(plugs(UPPER, False, True, advert=7))
        clock.now += 10
    assert notices == []


def test_one_broken_plug_does_not_stop_the_others(clock, boot, notices, driver):
    driver["value"] = RuntimeError("anything")
    both = plugs(FOGGER, False, True)
    both["plugs"]["v0"].update(plugs("N. Heater", True, False)["plugs"]["v0"])
    result = desired_states.task(both)["plugs"]["v0"]
    assert driver["calls"] == ["turnon", "turnoff"]
    assert result["N. Heater"] == {"ToggleResult": False, "Code": "0001"}
