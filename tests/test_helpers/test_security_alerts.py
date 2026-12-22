import json
import os
import time

import pytest

import executors.security_push as security_push
from helpers import events, security_alerts


@pytest.fixture
def mac_events(monkeypatch):
    seen = []
    monkeypatch.setattr(events, "record", lambda kind, detail: seen.append((kind, detail)))
    return seen


@pytest.fixture
def aws(monkeypatch):
    sent = []
    monkeypatch.setattr(security_push, "publish", sent.extend)
    return sent


@pytest.fixture
def aws_down(monkeypatch):
    calls = []

    def fail(payloads):
        calls.append(payloads)
        raise OSError("no network")
    monkeypatch.setattr(security_push, "publish", fail)
    return calls


def test_goes_to_the_mac_and_to_aws(mac_events, aws):
    security_alerts.record("ssh.new_login", "a")
    security_alerts.record("ssh.login", "b", alert=False)
    assert mac_events == [("security.ssh.new_login", "a"), ("security.ssh.login", "b")]
    assert security_alerts.flush() is True
    assert [list(p) for p in aws] == [["security_alert"], ["security_log"]]
    assert aws[0]["security_alert"][0]["detail"] == "a"
    assert "alert" not in aws[0]["security_alert"][0]
    aws.clear()
    assert security_alerts.flush() is True and aws == []


def test_text_from_outside_cannot_forge_a_line(aws):
    security_alerts.record("deploy", "x\n2026 fake\x1b[0m é" + "y" * 1000)
    security_alerts.flush()
    detail = aws[0]["security_alert"][0]["detail"]
    assert detail.startswith("x?2026 fake?[0m ?y") and len(detail) == security_alerts.MAX_DETAIL


def test_same_notice_waits_only_once(security_outbox):
    security_alerts.record("deploy", "a")
    security_alerts.record("deploy", "a")
    assert len(security_outbox.read_text().splitlines()) == 1


def test_large_queue_goes_in_batches(aws):
    for i in range(security_alerts.BATCH + 1):
        security_alerts.record("x", i)
    security_alerts.flush()
    assert [len(p["security_alert"]) for p in aws] == [security_alerts.BATCH, 1]


def test_full_outbox_keeps_the_oldest(monkeypatch, security_outbox):
    monkeypatch.setattr(security_alerts, "MAX_BYTES", 10)
    security_alerts.record("x", "first")
    security_alerts.record("x", "second")
    security_alerts.record("x", "third")
    kinds = [(json.loads(line)["kind"], json.loads(line)["alert"]) for line in security_outbox.read_text().splitlines()]
    assert kinds == [("x", True), ("notices.dropped", True)]  # said once, not dropped silently


def test_failure_keeps_notices_and_backs_off(aws_down, monkeypatch, security_outbox):
    security_alerts.record("x", "kept")
    assert security_alerts.flush() is False
    assert security_alerts.flush() is False and len(aws_down) == 1  # backing off
    assert security_alerts.flush(force=True) is False and len(aws_down) == 2
    security_alerts.record("x", "later")
    os.utime(f"{security_outbox}.failed", (time.time() - 400,) * 2)
    sent = []
    monkeypatch.setattr(security_push, "publish", sent.extend)
    assert security_alerts.flush() is True
    assert [p["security_alert"][0]["detail"] for p in sent] == ["kept", "later"]
    assert not os.path.exists(f"{security_outbox}.failed")


def test_half_a_line_is_skipped(aws, security_outbox):
    security_outbox.write_text('{"kind": "x", "detail": "ok", "alert": true}\n{"kin')
    assert security_alerts.flush() is True
    assert [n["detail"] for n in aws[0]["security_alert"]] == ["ok"]


def test_never_raises_when_the_card_is_unwritable(monkeypatch, tmp_path, aws):
    monkeypatch.setattr(security_alerts, "OUTBOX_PATH", str(tmp_path / "missing" / "outbox"))
    security_alerts.record("x", "y")
    monkeypatch.setattr(os.path, "exists", lambda p: True)
    assert security_alerts.flush() is False


def test_payload_is_json(security_outbox):
    security_alerts.record("x", "y")
    assert json.loads(security_outbox.read_text())["at"][-6] in "+-"


def test_a_damaged_byte_does_not_stop_the_notices(aws, security_outbox):
    security_outbox.write_bytes(b'{"kind": "x", "detail": "ok", "alert": true}\n\xff\x00\n')
    security_alerts.record("x", "after")
    assert security_alerts.flush() is True
    assert [n["detail"] for n in aws[0]["security_alert"]] == ["ok", "after"]
