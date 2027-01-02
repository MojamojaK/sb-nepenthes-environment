"""The loop and everything it talks to over the network: AWS, the Mac server, key-watch and SwitchBot's device list."""
import copy
import datetime

import pytest

from config import settings
from tests.integration.harness import device_list, eventually
from tests.integration.world import COOLERS, METERS, PLUGS


@pytest.fixture
def cool(pi):
    """Everything is as wanted, so nothing needs switching but the fogger."""
    pi.world.set(temperature=23.8, humidity=90)
    return pi


def document(**changes):
    return {**copy.deepcopy(settings.factory_default()), **changes}


def until(pi, minutes):
    return datetime.datetime.fromtimestamp(pi.world.now + minutes * 60, datetime.timezone.utc).isoformat()


def kinds(pi):
    return [e["kind"] for e in pi.mac.events]


def sent_all(pi):
    return eventually(lambda: pi.mac.cycles and pi.mac.cycles[-1]["cycle_at"] >= pi.world.local(pi.world.now - 120).isoformat())


def test_what_aws_gets(cool):
    cool.start().run(minutes=10)
    assert set(cool.aws.clients) == {"nepenthes-test"}
    states = cool.aws.states()
    assert [m for _, m in states][-1] == {"should_heartbeat": True, "loop_alive": True}
    assert [m for _, m in states][0] == {"should_heartbeat": True, "loop_alive": False}, "not before it has run for 5 minutes"
    assert all(110 <= b - a <= 140 for (a, _), (b, _) in zip(states, states[1:]))


def test_aws_gone_and_back(cool):
    cool.start().run(minutes=3)
    cool.aws.down()
    cool.run(minutes=10)
    assert "Log push failed" in cool.log()
    cool.world.set(temperature=28)
    cool.run(minutes=2)
    assert all(cool.world.on[c] for c in COOLERS), "the plants don't need AWS"
    cool.aws.up()
    back = cool.world.now
    cool.run(minutes=3)
    assert cool.aws.states(since=back)[-1][1]["should_heartbeat"]


def test_what_the_mac_gets(cool):
    cool.start().run(minutes=5)
    assert sent_all(cool)
    cycle = cool.mac.cycles[-1]
    assert cycle["cycle_at"].startswith("2027-03-01T12:0") and cycle["cycle_at"].endswith("+09:00")
    state = cycle["state"]
    assert set(state["meters"]["v0"]) == set(METERS) and set(state["plugs"]["v0"]) == set(PLUGS)
    assert state["meters"]["v0"]["N. Meter 1"]["Temperature"] == 23.8
    assert state["should_heartbeat"] is True and state["settings_version"] == 0 and state["maintenance"] is False
    assert "02:00:00" not in str(cool.mac.cycles), "no Bluetooth address leaves the Pi"
    assert cool.mac.refused == 0
    assert kinds(cool)[0] == "pi.start" and "plug.toggle" in kinds(cool)


@pytest.mark.parametrize("status", [530, 502, 403])
def test_mac_gone_and_back(cool, status):
    cool.start().run(minutes=3)
    assert sent_all(cool)
    before = len(cool.mac.cycles)
    cool.mac.status = status
    cool.run(minutes=10)
    assert eventually(lambda: cool.data("mac_queue.jsonl").exists())
    assert len(cool.mac.cycles) == before
    # The queue outlives a power cut
    cool.kill()
    cool.mac.status = None
    cool.start().run(minutes=4)
    assert sent_all(cool)
    times = [c["cycle_at"] for c in cool.mac.cycles]
    assert times == sorted(times) and len(set(times)) == len(times)
    gaps = [datetime.datetime.fromisoformat(b) - datetime.datetime.fromisoformat(a) for a, b in zip(times, times[1:])]
    assert max(gaps) < datetime.timedelta(minutes=2.5), "no reading is missing"
    assert not cool.data("mac_queue.jsonl").exists()


@pytest.mark.parametrize("outage_first", [False, True])
def test_broken_settings_route_holds_up_no_readings(cool, outage_first):
    cool.start().run(minutes=3)
    cool.mac.config_status = 500
    if outage_first:
        cool.mac.status = 530
        cool.run(minutes=4)
        cool.mac.status = None
    cool.run(minutes=6)
    assert sent_all(cool) and not cool.data("mac_queue.jsonl").exists()
    assert cool.log().count("No settings from the Mac server") == 1, "said once, not every minute"
    cool.mac.config_status = None
    cool.mac.settings = (9, document())
    cool.run(minutes=3)
    assert eventually(lambda: "settings.applied" in kinds(cool))


def test_new_settings_are_used_kept_and_reported(cool):
    cool.start().run(minutes=2)
    assert not any(cool.world.on[c] for c in COOLERS)
    warm = document()
    warm["temperature"] = {m: [["00:00", 18.0], ["23:59", 18.0]] for m in METERS}
    cool.mac.settings = (7, warm)
    cool.run(minutes=3)
    assert all(cool.world.on[c] for c in COOLERS), "23.8 degrees are now too warm"
    assert eventually(lambda: "settings.applied" in kinds(cool)) or (cool.run(minutes=2) and "settings.applied" in kinds(cool))
    cool.cron()
    assert cool.aws.notices("settings.changed", name="security_log")[0]["detail"] == "v0 -> v7"
    # After a restart without the Mac they still hold
    cool.kill()
    cool.mac.status = 530
    cool.start().run(minutes=3)
    assert cool.state()["meters"]["v0"]["N. Meter 1"]["Desired"]["Temperature"] == 18.0
    assert all(cool.world.on[c] for c in COOLERS)


@pytest.mark.parametrize("bad", [
    {"cooler": {"primary": 0.0, "secondary": 1.0}},
    {"heater": {"N. UV": -4, "N. Heater": 0.7}},
    {"surprise": 1},
    {"temperature": {"N. Meter 1": [["00:00", 90], ["12:00", 90]], "N. Meter 2": [["00:00", 90], ["12:00", 90]]}},
])
def test_bad_settings_are_refused_whole(cool, bad):
    cool.mac.settings = (8, document(**bad))
    cool.start().run(minutes=4)
    assert eventually(lambda: "settings.rejected" in kinds(cool))
    assert "settings.applied" not in kinds(cool) and not cool.data("settings.json").exists()
    assert cool.state()["meters"]["v0"]["N. Meter 1"]["Desired"]["Temperature"] == 24.0


def test_an_override_ends_by_itself_and_keeps_the_pump_rule(cool):
    cool.start().run(minutes=2)
    cool.mac.settings = (3, document(overrides=[
        {"id": "a", "type": "plug", "target": "N. Peltier Upper", "on": True, "until": until(cool, 12)}]))
    cool.run(minutes=5)
    assert cool.world.on["N. Peltier Upper"] and cool.world.on["N. Pump"]
    cool.run(minutes=12)
    assert not cool.world.on["N. Peltier Upper"] and cool.world.without_pump == []


def test_nobody_can_cook_the_plants(make_pi):
    pi = make_pi("2027-03-01 20:00")
    pi.world.set(temperature=31, humidity=90)
    pi.mac.settings = (4, document(overrides=[
        {"id": a, "type": "plug", "target": a, "on": True, "until": until(pi, 300)} for a in ("N. UV", "N. Heater")]))
    pi.start().run(minutes=6)
    assert pi.state()["meters"]["v0"] and eventually(lambda: "settings.applied" in kinds(pi))
    assert not pi.world.on["N. Heater"] and not pi.world.on["N. UV"]


def test_beats_need_the_watch_over_logins(cool):
    cool.start().run(minutes=12, step=10)
    assert cool.key_watch.beats == [], "healthcheck hasn't run yet"
    cool.run(minutes=20, step=10, cron=5)
    assert eventually(lambda: len(cool.key_watch.beats) >= 3)
    at, beat = cool.key_watch.beats[-1]
    assert set(beat) == {"nepenthes-pi"} and abs(datetime.datetime.fromisoformat(beat["nepenthes-pi"]).timestamp() - at) < 60
    # cron stops: so do the beats
    stopped = cool.world.now
    cool.run(minutes=40, step=30)
    assert max(t for t, _ in cool.key_watch.beats) - stopped < 16 * 60


def test_device_list_from_switchbot(make_pi):
    """A new Pi without a list, with the key in .env."""
    pi = make_pi(SB_TOKEN="made-up-token", SB_SECRET_KEY="made-up-secret")
    pi.data("device_config.json").unlink()
    pi.world.set(temperature=28, humidity=90)
    pi.start().run(minutes=3)
    assert pi.load("device_config.json") == device_list(), "only the plants' devices"
    assert all(pi.world.on[c] for c in COOLERS)
    # An answer without a known device isn't believed
    pi.switchbot.devices[:] = pi.switchbot.devices[1:]
    pi.run(minutes=65, step=60)
    assert pi.switchbot.asked >= 2 and pi.load("device_config.json") == device_list()
    assert "known devices are missing" in pi.log()


def test_wrong_switchbot_key_and_no_list(make_pi):
    pi = make_pi(SB_TOKEN="wrong", SB_SECRET_KEY="wrong")
    pi.data("device_config.json").unlink()
    pi.start().run(minutes=3)
    assert "HTTP Error 401" in pi.log() and pi.world.switched == []
    assert not pi.data("heartbeat.json").exists()
