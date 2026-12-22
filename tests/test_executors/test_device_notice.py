import pytest

from executors import device_notice
from helpers import security_alerts


@pytest.fixture
def run(monkeypatch, tmp_path):
    sent, clock = [], [0.0]
    monkeypatch.setattr(security_alerts, "record", lambda kind, detail, alert=True: sent.append((kind, detail)))
    monkeypatch.setattr(device_notice.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(device_notice, "STATE_PATH", str(tmp_path / "dead.json"))
    monkeypatch.setattr(device_notice, "_told", None)
    monkeypatch.setattr(device_notice, "_since", {})

    def cycle(valid, later=0):
        clock[0] += later
        assert device_notice.task({"meters": {"v0": {"M1": {"Valid": valid}, "M2": {"Valid": True}}}}) == {}
        return [k for k, _ in sent]
    return cycle


def restart(monkeypatch):
    monkeypatch.setattr(device_notice, "_told", None)
    monkeypatch.setattr(device_notice, "_since", {})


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
    with open(device_notice.STATE_PATH, "w") as f:
        f.write(text)
    run(False)
    assert run(False, 1800) == ["meter.dead"]


def test_a_full_card_does_not_stop_the_loop(run, monkeypatch, tmp_path):
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(device_notice, "STATE_PATH", str(tmp_path / "file" / "x"))
    run(False)
    assert run(False, 1800) == ["meter.dead"]


@pytest.fixture
def feed(run, monkeypatch):
    sent, clock = [], [0.0]
    monkeypatch.setattr(security_alerts, "record", lambda kind, detail, alert=True: sent.append((kind, detail)))
    monkeypatch.setattr(device_notice.time, "monotonic", lambda: clock[0])

    def cycle(meters, plugs, later=0):
        clock[0] += later
        device_notice.task({"meters": {"v0": {a: {"Valid": v} for a, v in meters.items()}},
                            "plugs": {"v0": {a: {"Valid": v} for a, v in plugs.items()}}})
        return [k for k, _ in sent]
    cycle.sent = sent
    return cycle


def test_no_meter_at_all_is_told_early_and_honestly(feed):
    dead, up = {"M1": False, "M2": False}, {"P": True}
    feed(dead, up)
    assert feed(dead, up, 299) == []
    assert feed(dead, up, 1) == ["meter.all_dead"]
    assert "OFF" in feed.sent[0][1]
    assert feed(dead, up, 1500) == ["meter.all_dead", "meter.dead", "meter.dead"]
    assert not any("follows the other" in detail for _, detail in feed.sent)
    assert feed({"M1": False, "M2": True}, up)[3:] == ["meter.back", "meter.back"]


def test_an_unheard_plug_is_named(feed):
    feed({"M": True}, {"P": False, "Q": True, "N. Fan": False})
    assert feed({"M": True}, {"P": False, "Q": True, "N. Fan": False}, 1800) == ["plug.unseen"]
    assert feed.sent[0][1].startswith("P ")
    assert feed({"M": True}, {"P": True, "Q": True})[1:] == ["plug.seen"]


def test_no_flood_of_notices_while_bluetooth_is_down(feed):
    feed({"M": False}, {"P": False, "Q": False})
    assert feed({"M": False}, {"P": False, "Q": False}, 5000) == []
