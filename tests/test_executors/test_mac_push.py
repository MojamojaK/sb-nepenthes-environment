import datetime
import json
from unittest.mock import MagicMock

import pytest

from executors import mac_push


@pytest.fixture
def client(monkeypatch):
    c = MagicMock()
    monkeypatch.setattr(mac_push, "MAC_INGEST_URL", "https://mac.example.com")
    monkeypatch.setattr(mac_push, "_client", c)
    monkeypatch.setattr(mac_push, "_last_push", None)
    return c


def test_off_without_a_url(client, monkeypatch):
    monkeypatch.setattr(mac_push, "MAC_INGEST_URL", "")
    assert mac_push.task({}) == {}
    client.submit.assert_not_called()


def test_once_a_minute(client, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(mac_push.time, "monotonic", lambda: clock[0])
    for clock[0] in (100.0, 130.0, 161.0):
        mac_push.task({})
    assert client.submit.call_count == 2


def test_cycle_has_offsets_and_no_addresses(client):
    mac_push.task({"meters": {"v0": {"N. Meter 1": {"MacAddress": "AA:BB:CC:DD:EE:FF", "Temperature": 20.5,
                                                    "Datetime": datetime.datetime(2026, 12, 19, 18, 0)}}}})
    text = client.submit.call_args[0][0]
    assert "AA:BB" not in text
    cycle = json.loads(text)
    assert datetime.datetime.fromisoformat(cycle["cycle_at"]).tzinfo is not None
    meter = cycle["state"]["meters"]["v0"]["N. Meter 1"]
    assert datetime.datetime.fromisoformat(meter["Datetime"]).tzinfo is not None
    assert cycle["state"]["settings_version"] == 0 and cycle["state"]["maintenance"] is False


def test_never_raises(client):
    client.submit.side_effect = RuntimeError("boom")
    assert mac_push.task({}) == {}


def test_makes_one_client(monkeypatch):
    monkeypatch.setattr(mac_push, "_client", None)
    monkeypatch.setattr(mac_push, "MAC_INGEST_URL", "https://mac.example.com/api/pi/ingest")
    made = mac_push._get_client()
    assert made is mac_push._get_client()
    assert made._host == "mac.example.com"
