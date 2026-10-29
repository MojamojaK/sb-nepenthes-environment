import json
import subprocess
import pytest
from unittest.mock import MagicMock, patch

import drivers.jackery_poller as poller_mod
from drivers.jackery_poller import JackeryPoller, POLL_INTERVAL_SECONDS, SEEN_WITHIN_SECONDS, \
    READ_TIMEOUT_SECONDS

KEY = bytes.fromhex("413132333435a1b2c3d4e5f6362a5359316335423940")
ADV = {"Serial": "JE1000C24A12345", "Model": 5, "Battery": 77, "Key": KEY, "AddrType": "public"}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def ok_run(status=None):
    out = json.dumps(status or {"Battery": 80, "BatteryStatus": 0})
    return MagicMock(return_value=MagicMock(returncode=0, stdout="log line\n" + out + "\n", stderr=""))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def poller(clock):
    p = JackeryPoller(clock=clock)
    with patch.object(poller_mod, "advertisement_from_scan_entry", return_value=dict(ADV)):
        p.on_discovery(MagicMock(addr="aa:bb:cc:dd:ee:ff"))
    return p


class TestDiscovery:
    def test_unknown_station_never_polls(self, clock):
        p = JackeryPoller(clock=clock)
        with patch.object(poller_mod.subprocess, "run") as run:
            assert p.poll() is None
        run.assert_not_called()

    def test_ignores_other_devices(self, clock):
        p = JackeryPoller(clock=clock)
        with patch.object(poller_mod, "advertisement_from_scan_entry", return_value=None):
            p.on_discovery(MagicMock(addr="11:22:33:44:55:66"))
        assert p.station is None

    def test_bad_advertisement_does_not_raise(self, clock):
        p = JackeryPoller(clock=clock)
        with patch.object(poller_mod, "advertisement_from_scan_entry", side_effect=ValueError("bad hex")):
            p.on_discovery(MagicMock(addr="11:22:33:44:55:66"))
        assert p.station is None


class TestPoll:
    def test_reads_and_adds_serial_and_datetime(self, poller):
        run = ok_run()
        with patch.object(poller_mod.subprocess, "run", run):
            result = poller.poll()
        assert result["jackery"]["Battery"] == 80
        assert result["jackery"]["Serial"] == "JE1000C24A12345"
        assert "Datetime" in result["jackery"]
        args, kwargs = run.call_args
        assert args[0][-3:] == ["read", "aa:bb:cc:dd:ee:ff", "public"]
        assert kwargs["input"] == KEY.hex()
        assert kwargs["timeout"] == READ_TIMEOUT_SECONDS
        assert kwargs["cwd"] == poller_mod.PROJECT_ROOT

    def test_key_never_in_reading(self, poller):
        with patch.object(poller_mod.subprocess, "run", ok_run()):
            result = poller.poll()
        dumped = json.dumps(result, default=str)
        assert KEY.hex() not in dumped and "Key" not in result["jackery"]

    def test_respects_poll_interval(self, poller, clock):
        run = ok_run()
        with patch.object(poller_mod.subprocess, "run", run):
            assert poller.poll() is not None
            clock.t += POLL_INTERVAL_SECONDS - 1
            poller.last_seen = clock.t
            assert poller.poll() is None
            clock.t += 1
            poller.last_seen = clock.t
            assert poller.poll() is not None
        assert run.call_count == 2

    def test_skips_when_not_advertising_recently(self, poller, clock):
        clock.t += SEEN_WITHIN_SECONDS + 1
        with patch.object(poller_mod.subprocess, "run") as run:
            assert poller.poll() is None
        run.assert_not_called()

    @pytest.mark.parametrize("failure", [
        subprocess.TimeoutExpired(cmd="x", timeout=READ_TIMEOUT_SECONDS),
        OSError("no python"),
    ])
    def test_exceptions_yield_no_reading(self, poller, failure):
        with patch.object(poller_mod.subprocess, "run", side_effect=failure):
            assert poller.poll() is None
        assert poller.failures == 1

    @pytest.mark.parametrize("stdout,code", [
        ("", 1),                 # station did not answer
        ("not json\n", 0),
        ("[1, 2]\n", 0),
        ("", 0),
    ])
    def test_bad_output_yields_no_reading(self, poller, stdout, code):
        run = MagicMock(return_value=MagicMock(returncode=code, stdout=stdout, stderr="boom"))
        with patch.object(poller_mod.subprocess, "run", run):
            assert poller.poll() is None

    def test_recovers_after_failures(self, poller, clock):
        with patch.object(poller_mod.subprocess, "run", side_effect=OSError("x")):
            for _ in range(5):
                poller.poll()
                clock.t += POLL_INTERVAL_SECONDS
                poller.last_seen = clock.t
        assert poller.failures == 5
        with patch.object(poller_mod.subprocess, "run", ok_run()):
            assert poller.poll() is not None
        assert poller.failures == 0
