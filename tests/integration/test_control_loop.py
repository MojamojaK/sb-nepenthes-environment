"""The control loop itself: what it switches, when, and what it does when something is missing."""
import datetime

import pytest

from config import desired_states as factory
from tests.integration.harness import eventually
from tests.integration.world import COOLERS, METERS, PLUGS

HEATERS = ["N. UV", "N. Heater"]
SWITCHED = factory.PLUG_TASK_PRIORITY


def running(pi):
    return {a for a in SWITCHED if pi.world.on[a]}


def problems(pi):
    return [line for line in pi.log().splitlines() if " ERROR " in line or " WARNING " in line]


class HalfDay:
    """Twelve hours with cron, and what has to hold in any of them."""

    def __init__(self, pi):
        self.pi, self.world = pi.boot(), pi.world
        self.hourly = {}
        for n in range(1, 13):
            pi.run(until=self.world.start + n * 3600, step=100, cron=10)
            now = self.world.local()
            targets = {m: factory.desired_temperature(m, now.replace(tzinfo=None)) for m in METERS}
            self.hourly[now.hour] = (dict(self.world.temperature), targets)

        # A cooler or heater never ran without the pump
        assert self.world.without_pump == []
        # AWS heard from it all the time, and the owner was told nothing
        states = pi.aws.states()
        assert all(m["should_heartbeat"] for _, m in states)
        assert all(m["loop_alive"] for t, m in states if t > self.world.start + 900)
        assert max(b - a for (a, _), (b, _) in zip(states, states[1:])) < 300
        assert pi.aws.notices() == [] and pi.reboots == 0
        # The Mac has a reading of every cycle, key-watch a beat about every five to ten minutes
        assert eventually(lambda: len(pi.mac.cycles) == len(pi.states()))
        beats = [t for t, _ in pi.key_watch.beats]
        assert beats[0] < self.world.start + 1200 and self.world.now - beats[-1] < 1200
        assert max(b - a for a, b in zip(beats, beats[1:])) < 1200
        assert problems(pi) == []

    def was_on(self, alias, clock):
        """Whether the plug was on at hh:mm of these twelve hours."""
        start = self.world.local(self.world.start)
        t = start.replace(hour=int(clock[:2]), minute=int(clock[3:]))
        t = (t if t >= start else t + datetime.timedelta(days=1)).timestamp()
        return ([False] + [on for s, _, on in self.world.switches(alias) if s <= t])[-1]


def test_a_night(make_pi):
    night = HalfDay(make_pi("2027-03-01 18:00"))
    # Cooled down from the evening on, with both coolers used in turn
    assert {a for _, a, on in night.world.switched if a in COOLERS and on} == set(COOLERS)
    for hour in (22, 0, 2, 4, 5):
        readings, targets = night.hourly[hour]
        above = [readings[m] - targets[m] for m in METERS]
        # The warmer one decides, measured by its own target; the other may get colder than it has to
        assert -1.5 <= max(above) <= 1.5, (hour, readings, targets)
    assert not any(night.was_on("N. UV", c) for c in ("18:30", "21:00", "00:00", "03:00", "05:00"))
    assert [night.was_on("N. ExtFan", c) for c in ("04:45", "04:55", "05:05")] == [False, True, False]


def test_a_day(make_pi):
    day = HalfDay(make_pi("2027-03-01 05:30"))
    assert [day.was_on("N. UV", c) for c in ("05:35", "06:05", "10:00", "13:10", "13:20")] == [False, True, True, True, False]
    assert [day.was_on("N. ExtFan", c) for c in ("13:25", "13:40", "15:50")] == [False, True, True]
    assert not any(day.was_on(c, "11:00") for c in COOLERS)
    for hour in (10, 11, 12):
        readings, targets = day.hourly[hour]
        assert all(readings[m] >= targets[m] - 3 for m in METERS), (hour, readings, targets)


def test_pump_goes_first_and_stops_last(pi):
    pi.world.set(temperature=28, humidity=90)
    pi.start().run(minutes=2)
    assert {"N. Pump", *COOLERS} <= running(pi)
    pi.world.set(temperature=23.5)
    pi.run(minutes=3)
    order = [(a, on) for _, a, on in pi.world.switched if a in ["N. Pump", *COOLERS]]
    assert order[0] == ("N. Pump", True)
    assert not running(pi) & set(COOLERS)
    assert pi.world.without_pump == []


def test_pump_stops_after_the_last_cooler(make_pi):
    pi = make_pi("2027-03-01 20:00")
    pi.world.set(temperature=24, humidity=90)
    pi.start().run(minutes=2)
    assert {"N. Pump", *COOLERS} <= running(pi)
    pi.world.set(temperature=14.7)  # a little less than wanted
    pi.run(minutes=3)
    off = [a for _, a, on in pi.world.switched if not on and a in ["N. Pump", *COOLERS]]
    assert off[-1] == "N. Pump" and set(off[:-1]) == set(COOLERS)
    assert pi.world.without_pump == []


def test_nothing_is_switched_before_the_first_reading(pi):
    pi.world.unheard.update(METERS)
    pi.start().run(minutes=1.5)
    assert pi.world.switched == []
    assert pi.data("heartbeat.json").exists()  # healthcheck must not take the wait for a hang


def test_one_meter_lost_and_back(make_pi):
    pi = make_pi("2027-03-01 20:00")
    pi.world.set(temperature={"N. Meter 1": 14.5, "N. Meter 2": 24}, humidity=90)
    pi.start().run(minutes=2, step=10)
    assert set(COOLERS) <= running(pi)
    pi.world.unheard.add("N. Meter 1")
    pi.run(minutes=20, step=60)
    assert pi.state()["meters"]["v0"]["N. Meter 1"]["Valid"] is False
    assert set(COOLERS) <= running(pi), "the other meter still asks for cooling"
    assert pi.aws.notices() == []
    pi.run(minutes=30, step=60, cron=5)
    assert [n["kind"] for n in pi.aws.notices()] == ["meter.dead"]
    assert "N. Meter 1" in pi.aws.notices()[0]["detail"]
    assert all(m["should_heartbeat"] for _, m in pi.aws.states())
    pi.world.unheard.clear()
    pi.run(minutes=5, step=30, cron=5)
    assert [n["kind"] for n in pi.aws.notices()] == ["meter.dead", "meter.back"]


def test_all_meters_lost_and_back(make_pi):
    pi = make_pi("2027-03-01 20:00")
    pi.world.set(temperature=24, humidity=90)
    pi.start().run(minutes=2, step=10)
    assert {"N. Pump", *COOLERS} <= running(pi)
    pi.world.unheard.update(METERS)
    lost = pi.world.now
    pi.run(minutes=25, step=30, cron=5)
    # Blind: no cooling or heating, but the fogger goes on, and the loop is no reason for a restart
    assert running(pi) == {"N. Fogger"}
    assert pi.world.without_pump == []
    assert [n["kind"] for n in pi.aws.notices()] == ["meter.all_dead"]
    assert pi.reboots == 0
    last = pi.aws.states(since=lost + 1200)[-1][1]
    assert last == {"should_heartbeat": False, "loop_alive": True}
    pi.world.unheard.clear()
    pi.run(minutes=5, step=10, cron=5)
    assert {"N. Pump", *COOLERS} <= running(pi)
    assert [n["kind"] for n in pi.aws.notices()] == ["meter.all_dead", "meter.back"]


@pytest.mark.parametrize("fault", ["refuses", "silent", "hangs"])
def test_a_plug_that_takes_no_command(pi, fault):
    pi.world.set(temperature=20, humidity=50)  # too cold and too dry
    pi.world.fault["N. Fogger"] = fault
    pi.start().run(minutes=12, step=5, cron=2)
    # Everything else is switched all the same
    assert {"N. Pump", "N. UV", "N. Heater"} <= running(pi)
    assert not pi.world.on["N. Fogger"]
    notices = pi.aws.notices()
    assert [n["kind"] for n in notices] == ["plug.refused"] and "N. Fogger" in notices[0]["detail"]
    assert pi.reboots == 0
    # It is tried less and less often
    tries = [t for t, a in pi.world.tries if a == "N. Fogger"]
    tries = [t for t, before in zip(tries, [0, *tries]) if t - before > 10]  # three in a row are one try
    gaps = [b - a for a, b in zip(tries, tries[1:])]
    assert gaps[-1] >= 120 > 60 > gaps[0], gaps
    pi.world.fault.clear()
    pi.run(minutes=8, step=5, cron=2)
    assert pi.world.on["N. Fogger"]
    assert [n["kind"] for n in pi.aws.notices()] == ["plug.refused", "plug.answers"]


def test_a_plug_that_says_yes_and_does_nothing(pi):
    pi.world.set(temperature=20, humidity=50)
    pi.world.fault["N. Fogger"] = "ignores"
    pi.start().run(minutes=10, step=5, cron=5)
    assert [n["kind"] for n in pi.aws.notices()] == ["plug.refused"]
    assert pi.aws.states()[-1][1]["should_heartbeat"]


def test_a_cooler_that_refuses_to_stop_keeps_its_pump(make_pi):
    pi = make_pi("2027-03-01 20:00")
    pi.world.set(temperature=24, humidity=90)
    pi.start().run(minutes=2)
    pi.world.fault["N. Peltier Upper"] = "refuses"
    pi.world.set(temperature=14.7)
    pi.run(minutes=10)
    assert running(pi) & {"N. Pump", *COOLERS} == {"N. Pump", "N. Peltier Upper"}
    assert pi.world.without_pump == []


@pytest.mark.parametrize("temperature", [28, 20])  # too warm, too cold
@pytest.mark.parametrize("fault", ["refuses", "ignores"])
def test_without_the_pump_nothing_cools_or_heats(pi, temperature, fault):
    pi.world.set(temperature=temperature, humidity=90)
    pi.world.fault["N. Pump"] = fault
    pi.start().run(minutes=10, step=5, cron=5)
    assert not running(pi) & {"N. Pump", *COOLERS, *HEATERS} and pi.world.without_pump == []
    assert [n["kind"] for n in pi.aws.notices()] == ["plug.refused"] and "N. Pump" in pi.aws.notices()[0]["detail"]
    pi.world.fault.clear()
    pi.run(minutes=8, step=5)
    assert running(pi) & {*COOLERS, *HEATERS} and pi.world.on["N. Pump"] and pi.world.without_pump == []


def test_pump_switched_off_by_hand(pi):
    pi.world.set(temperature=28, humidity=90)
    pi.start().run(minutes=3)
    assert {"N. Pump", *COOLERS} <= running(pi)
    pi.world.on["N. Pump"] = False  # the button on the plug
    pressed = pi.world.now
    pi.run(minutes=2)
    assert {"N. Pump", *COOLERS} <= running(pi)
    assert pi.world.switches("N. Pump", since=pressed)[0][0] - pressed < 30, "on again with the next scan"


def test_a_plug_that_is_not_heard(pi):
    pi.world.set(temperature=24, humidity=90)
    pi.start().run(minutes=2, step=10)
    pi.world.unheard.add("N. ExtFan")
    pi.run(minutes=55, step=60, cron=5)
    assert [n["kind"] for n in pi.aws.notices()] == ["plug.unseen"]
    last = pi.aws.states()[-1][1]
    assert last == {"should_heartbeat": False, "loop_alive": True}
    assert pi.reboots == 0


def test_the_only_watched_fan_may_be_out_of_range(pi):
    pi.world.unheard.add("N. Fan")
    pi.start().run(minutes=60, step=60, cron=10)
    assert pi.aws.states()[-1][1]["should_heartbeat"] and pi.aws.notices() == []
    assert not [c for c in pi.world.switched if c[1] == "N. Fan"]


def test_frozen_coolant_gets_a_pause(make_pi):
    pi = make_pi("2027-03-01 20:00")
    pi.world.set(temperature=20, humidity=90)
    pi.start().run(minutes=2, step=10)
    assert set(COOLERS) <= running(pi)
    pi.world.set(temperature=20.6)  # warmer although both coolers run
    pi.run(minutes=35, step=30)
    assert pi.state()["cooler_frozen"] is True
    assert not running(pi) & {"N. Pump", *COOLERS, *HEATERS}
    assert pi.world.without_pump == []
    # A restart must not end the pause
    pi.kill()
    pi.start().run(minutes=30, step=60)
    assert pi.state()["cooler_frozen"] is True
    pi.run(minutes=70, step=60)
    assert pi.state()["cooler_frozen"] is False and set(COOLERS) <= running(pi)


def test_an_empty_fogger_is_left_off_for_a_while(pi):
    pi.world.set(temperature=24, humidity=50)
    pi.world.no_power.add("N. Fogger")
    pi.start().run(minutes=14)
    assert [on for _, _, on in pi.world.switches("N. Fogger")] == [True, False]
    pi.world.no_power.clear()
    pi.run(minutes=5)
    assert [on for _, _, on in pi.world.switches("N. Fogger")] == [True, False, True]
    assert pi.world.on["N. Fogger"]


def test_restart_in_the_middle_of_cooling(make_pi):
    pi = make_pi("2027-03-01 20:00")
    pi.world.set(temperature=24, humidity=90)
    pi.start().run(minutes=5)
    before = running(pi)
    pi.kill()
    pi.world.clock.advance(180)
    restarted = pi.world.now
    pi.start().run(minutes=3)
    assert running(pi) == before and pi.world.switches(since=restarted) == [], "nothing is switched off and on again"
    assert pi.world.without_pump == []


def test_restart_between_two_commands(make_pi):
    """The power goes right after the pump came on, before the coolers."""
    pi = make_pi("2027-03-01 20:00")
    pi.world.set(temperature=24, humidity=90)
    pi.start()
    while not pi.world.on["N. Pump"]:
        pi.run(minutes=0.1)
    pi.kill()
    pi.start().run(minutes=2)
    assert {"N. Pump", *COOLERS} <= running(pi) and pi.world.without_pump == []


def test_damaged_files_after_a_power_cut(pi):
    pi.world.set(temperature=28, humidity=90)
    pi.start().run(minutes=3)
    pi.kill()
    for name in pi.root.glob("data/*.json"):
        name.write_text(name.read_text()[:7])
    pi.start().run(minutes=3)  # the device list has a second copy
    assert set(COOLERS) <= running(pi)
    assert set(pi.state()["plugs"]["v0"]) == set(PLUGS)


def test_bluetooth_adapter_off(pi):
    pi.world.set(temperature=28, humidity=90)
    pi.start().run(minutes=10, cron=5)
    pi.world.bluetooth_error = (15, "Not Powered")
    pi.run(minutes=14, step=10)
    assert "Failed to execute management command 'scanend' (code: 11, error: Rejected)" in pi.log()
    pi.run(minutes=6, step=10, cron=1)
    assert pi.reboots == 1, "without Bluetooth a restart is the only help"


def test_clock_set_back_an_hour(pi):
    """Without a hardware clock the Pi can start with a wrong time that is corrected later."""
    pi.world.set(temperature=28, humidity=90)
    pi.start().run(minutes=5)
    pi.kill()
    pi.world.clock.advance(-3600)
    pi.start().run(minutes=5, cron=5)
    assert set(COOLERS) <= running(pi) and pi.reboots == 0
    assert pi.aws.states(since=pi.world.now - 200), "AWS is told again at once, not in an hour"


def test_time_zone_is_the_plants(pi):
    pi.start().run(minutes=1)
    assert pi.states()[0]["meters"]["v0"]["N. Meter 1"]["Datetime"].startswith("2027-03-01 12:0")
    assert datetime.datetime.fromtimestamp(pi.world.start, datetime.timezone.utc).hour == 3
