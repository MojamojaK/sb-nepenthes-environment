import pytest

from executors import meter_notice
from helpers import security_alerts


@pytest.fixture
def run(monkeypatch, tmp_path):
    sent, clock = [], [0.0]
    monkeypatch.setattr(security_alerts, "record", lambda kind, detail, alert=True: sent.append((kind, detail)))
    monkeypatch.setattr(meter_notice.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(meter_notice, "STATE_PATH", str(tmp_path / "dead.json"))
    monkeypatch.setattr(meter_notice, "_told", None)
    monkeypatch.setattr(meter_notice, "_since", {})

    def cycle(valid, later=0):
        clock[0] += later
        assert meter_notice.task({"meters": {"v0": {"M1": {"Valid": valid}}}}) == {}
        return [k for k, _ in sent]
    return cycle


def restart(monkeypatch):
    monkeypatch.setattr(meter_notice, "_told", None)
    monkeypatch.setattr(meter_notice, "_since", {})


def test_tells_once_and_when_it_is_back(run):
    assert run(False) == []
    assert run(False, 1799) == []
    assert run(False, 1) == ["meter.dead"]
    assert run(False, 90000) == ["meter.dead"]
    assert run(True) == ["meter.dead", "meter.back"]


def test_a_short_gap_tells_nobody(run):
    run(False)
    run(True, 1000)
    assert run(False, 1000) == []


def test_a_reboot_does_not_tell_again(run, monkeypatch):
    run(False)
    run(False, 1800)
    restart(monkeypatch)
    run(False)
    assert run(False, 1800) == ["meter.dead"]


@pytest.mark.parametrize("text", ["{half", "3"])
def test_a_damaged_file_starts_over(run, text):
    with open(meter_notice.STATE_PATH, "w") as f:
        f.write(text)
    run(False)
    assert run(False, 1800) == ["meter.dead"]


def test_a_full_card_does_not_stop_the_loop(run, monkeypatch, tmp_path):
    monkeypatch.setattr(meter_notice, "STATE_PATH", str(tmp_path / "missing" / "x"))
    run(False)
    assert run(False, 1800) == ["meter.dead"]
