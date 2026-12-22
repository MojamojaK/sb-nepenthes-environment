"""The loop as a whole: made-up adverts in, plug commands and the heartbeat file out."""
import datetime
import json

import pytest

import nepenthes
from config import desired_states as factory
from evaluators import heartbeat
from executors import desired_states, device_notice, key_watch, log_push, mac_push
from executors import heartbeat as heartbeat_file
from helpers import cooler_balance, cooler_frozen, security_alerts

PLUGS = factory.PLUG_TASK_PRIORITY
MACS = {alias: f"AA:BB:CC:DD:EE:{i:02X}" for i, alias in enumerate(PLUGS)}


class Done(BaseException):
    pass


class Disconnected(Exception):
    pass


@pytest.fixture
def pi(monkeypatch, tmp_path):
    """A Pi with made-up devices. `run(scans, adverts)` runs main() for that many scans."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(heartbeat_file, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(device_notice, "STATE_PATH", str(tmp_path / "dead.json"))
    monkeypatch.setattr(device_notice, "_told", None)
    monkeypatch.setattr(device_notice, "_since", {})
    for module in (key_watch, log_push, mac_push):
        monkeypatch.setattr(module, "task", lambda data: {})
    monkeypatch.setattr(nepenthes, "MAC_SETTINGS", False)
    monkeypatch.setattr(nepenthes.events, "record_start", lambda: None)
    monkeypatch.setattr(desired_states.events, "record", lambda *a: None)
    monkeypatch.setattr(nepenthes.data_logger, "info", lambda text: None)
    monkeypatch.setattr(nepenthes, "TIMESYNC_DIR", str(tmp_path / "timesync"))
    monkeypatch.setattr(nepenthes, "_data", {})
    config = {"meters": {"v0": {"N. Meter 2": {"MacAddress": "x"}}}, "plugs": {"v0": {a: {"MacAddress": m} for a, m in MACS.items()}}}
    monkeypatch.setattr(nepenthes, "get_config", lambda: config)
    monkeypatch.setattr(nepenthes, "refresh_config", lambda: config)
    monkeypatch.setattr(nepenthes, "is_refresh_due", lambda: False)

    monkeypatch.setattr(nepenthes.bluepy.btle, "BTLEDisconnectError", Disconnected, raising=False)

    class Pi:
        clock = 1000.0
        states = {a: False for a in PLUGS}
        commands = []
        notices = []
        path = tmp_path
        scan_error = None

    pi = Pi()
    pi.states, pi.commands, pi.notices = dict(Pi.states), [], []
    monkeypatch.setattr(security_alerts, "record", lambda kind, detail, alert=True: pi.notices.append(kind))
    for module in (nepenthes, heartbeat, device_notice, desired_states):
        monkeypatch.setattr(module.time, "monotonic", lambda: pi.clock)
    monkeypatch.setattr(desired_states.time, "sleep", lambda s: None)

    def switch(mac, operation):
        alias = next(a for a, m in MACS.items() if m == mac)
        pi.commands.append((alias, operation))
        pi.states[alias] = operation == "turnon"
        return True, "0180" if operation == "turnon" else "0100"
    monkeypatch.setattr(desired_states, "switchbotplugmini", switch)

    def run(scans, temperature=25.0, plugs=PLUGS):
        left = [scans]

        class Scanner:
            def scan(self, **_):
                if left[0] == 0:
                    raise Done
                left[0] -= 1
                pi.clock += 5
                now = datetime.datetime.now()
                heard = {a: {"Switch": pi.states[a], "Power": 5.0, "Datetime": now} for a in plugs}
                nepenthes.on_update({"plugs": {"v0": heard}})
                if temperature is not None:
                    nepenthes.on_update({"meters": {"v0": {"N. Meter 2": {"Temperature": temperature, "Humidity": 90, "Datetime": now}}}})
                if pi.scan_error:
                    raise pi.scan_error
        monkeypatch.setattr(nepenthes, "_build_scanner", lambda config: Scanner())
        with pytest.raises(Done):
            nepenthes.main()
    pi.run = run
    pi.beat = lambda: (tmp_path / "heartbeat.json").exists()
    return pi


def test_a_hot_enclosure_gets_its_pump_first_then_both_coolers(pi):
    pi.run(6, temperature=35.0)
    thermal = [c for c in pi.commands if c[0] in ("N. Pump", "N. Peltier Upper", "N. Peltier Lower")]
    assert thermal == [("N. Pump", "turnon"), ("N. Peltier Upper", "turnon"), ("N. Peltier Lower", "turnon")]
    assert pi.beat()


def test_nothing_is_switched_during_the_first_scans(pi):
    pi.run(3, temperature=35.0)
    assert pi.commands == [] and not pi.beat()


def test_the_first_decision_waits_for_a_meter_but_not_for_ever(pi):
    """After a reboot the pump went off and on again because no meter had been heard yet."""
    pi.states["N. Pump"] = pi.states["N. Heater"] = True
    pi.run(12, temperature=None)
    assert pi.commands == [] and pi.beat()  # healthcheck must not take the wait for a hang
    pi.run(40, temperature=None)
    assert ("N. Heater", "turnoff") in pi.commands
    assert not any(state for alias, state in pi.states.items() if alias in ("N. Heater", "N. Peltier Upper", "N. Peltier Lower"))


def test_the_first_decision_waits_for_the_clock(pi):
    (pi.path / "timesync").mkdir()
    pi.run(10)
    assert pi.commands == []
    (pi.path / "timesync" / "synchronized").touch()
    pi.run(6, temperature=35.0)
    assert pi.commands


def test_a_failing_scan_is_not_the_end(pi):
    for error in (Disconnected("x"), RuntimeError("x")):
        pi.scan_error = error
        pi.run(5)
    assert pi.beat()


def test_a_device_never_heard_refreshes_the_list_once(pi, monkeypatch):
    calls = []
    config = nepenthes.get_config()
    monkeypatch.setattr(nepenthes, "refresh_config", lambda: calls.append(1) or config)
    pi.run(12, plugs=PLUGS[:-1])
    assert len(calls) == 1
    monkeypatch.setattr(nepenthes, "is_refresh_due", lambda: len(calls) == 1)
    pi.run(6)
    assert len(calls) == 2


def test_saved_settings_are_loaded(pi, monkeypatch):
    loaded = []
    monkeypatch.setattr(nepenthes, "MAC_SETTINGS", True)
    monkeypatch.setattr(nepenthes.settings, "load_saved", lambda: loaded.append(1))
    pi.run(1)
    assert loaded == [1]


def test_the_scanner_reports_to_the_loop():
    assert nepenthes._build_scanner({"meters": {"v0": {}}, "plugs": {"v0": {}}}) is not None
