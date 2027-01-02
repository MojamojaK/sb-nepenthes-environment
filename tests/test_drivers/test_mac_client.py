import datetime
import json
import time

import pytest

from config import settings
from drivers import mac_client
from drivers.mac_client import MacClient
from helpers import events


class FakeResponse:
    def __init__(self, status, body=b"", etag=None):
        self.status, self._body, self._etag = status, body, etag

    def read(self):
        return self._body

    def getheader(self, name):
        return self._etag if name == "ETag" else None


class FakeServer:
    """Stands in for http.client.HTTPSConnection."""

    def __init__(self):
        self.down = False
        self.cycles, self.events, self.requests = [], [], []
        self.config = FakeResponse(204)
        self.refuse = lambda cycle: False

    def __call__(self, host, port, timeout):
        return self

    def close(self):
        pass

    def request(self, method, path, body=None, headers=None):
        if self.down:
            raise OSError("no route")
        self.requests.append((method, path, headers))
        self._res = FakeResponse(200)
        if path == "/api/pi/ingest":
            cycles = json.loads(body)["cycles"]
            if any(self.refuse(c) for c in cycles):
                self._res = FakeResponse(400, b"bad")
            else:
                self.cycles += [c for c in cycles if c not in self.cycles]  # one sent twice is stored once
        elif path == "/api/pi/events":
            self.events += json.loads(body)["events"]
        elif path == "/api/pi/config":
            self._res = self.config

    def getresponse(self):
        return self._res


@pytest.fixture
def server(monkeypatch, tmp_path):
    s = FakeServer()
    monkeypatch.setattr(mac_client.http.client, "HTTPSConnection", s)
    monkeypatch.setattr(events, "EVENTS_PATH", str(tmp_path / "events.jsonl"))
    monkeypatch.setattr(events, "MAC_INGEST_URL", "https://mac.example.com")
    monkeypatch.setattr(events, "_last_toggles", {})
    monkeypatch.setattr(settings, "SETTINGS_PATH", str(tmp_path / "settings.json"))
    monkeypatch.setattr(settings, "_active", settings.Settings(settings.factory_default()))
    return s


@pytest.fixture
def client(tmp_path):
    return MacClient("https://mac.example.com", "id", "secret", str(tmp_path / "queue.jsonl"), pull_settings=True)


def send(client, *numbers):
    client._waiting.extend(json.dumps({"n": n}) for n in numbers)
    client.run_once()


def numbers(server):
    return [c["n"] for c in server.cycles]


def test_only_https():
    with pytest.raises(ValueError):
        MacClient("http://mac.example.com", "id", "secret", "q")


def test_sends_with_the_service_token(client, server, tmp_path):
    send(client, 1)
    assert numbers(server) == [1]
    assert server.requests[0][2]["CF-Access-Client-Id"] == "id"
    assert not (tmp_path / "queue.jsonl").exists()


def test_queue_survives_an_outage_and_a_restart_oldest_first(client, server, tmp_path):
    server.down = True
    send(client, 1)
    send(client, 2)
    with open(tmp_path / "queue.jsonl", "a") as f:
        f.write('{"n": 9')  # power cut in the middle of a line
    server.down = False
    again = MacClient("https://mac.example.com", "id", "secret", str(tmp_path / "queue.jsonl"))
    send(again, 3)
    assert numbers(server) == [1, 2, 3]
    assert not (tmp_path / "queue.jsonl").exists()


def test_same_client_recovers(client, server):
    server.down = True
    send(client, 1)
    send(client, 2)
    server.down = False
    send(client, 3)
    assert numbers(server) == [1, 2, 3]


def test_queue_keeps_the_newest_day(client, server, monkeypatch):
    monkeypatch.setattr(mac_client, "MAX_QUEUED", 10)
    monkeypatch.setattr(mac_client, "TRIM_SLACK", 2)
    server.down = True
    for n in range(30):
        send(client, n)
    assert len(client._read_queue()) <= 13
    server.down = False
    send(client, 30)
    assert numbers(server)[-10:] == list(range(21, 31))


def test_long_queue_goes_out_in_parts(client, server, monkeypatch):
    monkeypatch.setattr(mac_client, "BATCH", 2)
    monkeypatch.setattr(mac_client, "MAX_BATCHES", 2)
    send(client, *range(7))
    assert numbers(server) == [0, 1, 2, 3]
    send(client)
    assert numbers(server) == list(range(7))


def test_a_refused_cycle_does_not_hold_up_the_rest(client, server):
    server.refuse = lambda c: c["n"] == 2
    send(client, 1, 2, 3, 4)
    assert numbers(server) == [1, 3, 4]
    assert client._read_queue() == []


def test_access_errors_keep_the_readings(client, server, monkeypatch):
    monkeypatch.setattr(server, "getresponse", lambda: FakeResponse(403))
    send(client, 1)
    assert len(client._read_queue()) == 1


def test_events_are_sent_once(client, server):
    events.record_toggle("N. Pump", True, True, "01")
    events.record_toggle("N. Pump", False, False, "0b")
    events.record_toggle("N. Pump", False, False, "0b")  # the same failure again
    server.down = True
    send(client, 1)
    server.down = False
    send(client, 2)
    send(client, 3)
    assert [(e["kind"], e["detail"]) for e in server.events] == [
        ("plug.toggle", "N. Pump on"), ("plug.toggle_failed", "N. Pump off (code 0b)")]


def test_new_settings_are_used_and_saved(client, server):
    doc = settings.factory_default()
    doc["uv"]["to"] = "14:00"
    server.config = FakeResponse(200, json.dumps({"version": 3, "settings": doc}).encode(), '"v3"')
    send(client, 1)
    assert settings.active().version == 3
    assert settings._read(None).version == 3
    server.config = FakeResponse(304)
    send(client, 2)
    assert server.requests[-1][2]["If-None-Match"] == '"v3"'
    assert settings.active().version == 3


def test_switching_on_maintenance_mode_is_reported_past_the_mac(client, server, security_outbox):
    doc = settings.factory_default()
    server.config = FakeResponse(200, json.dumps({"version": 5, "settings": doc}).encode(), '"v5"')
    send(client, 1)
    until = datetime.datetime.now().astimezone() + datetime.timedelta(hours=2)
    doc["maintenance_until"] = until.isoformat()
    server.config = FakeResponse(200, json.dumps({"version": 6, "settings": doc}).encode(), '"v6"')
    send(client, 2)
    server.config = FakeResponse(200, json.dumps({"version": 7, "settings": doc}).encode(), '"v7"')
    send(client, 3)  # still the same window
    notices = [json.loads(line) for line in security_outbox.read_text().splitlines()]
    assert [(n["kind"], n["alert"]) for n in notices] == [
        ("settings.changed", False), ("settings.changed", False), ("maintenance.started", True), ("settings.changed", False)]
    assert notices[2]["detail"].startswith(f"until {until:%Y-%m-%d %H:%M}")


def test_bad_settings_keep_the_old_ones_and_are_reported_once(client, server):
    doc = settings.factory_default()
    doc["humidity"] = [["00:00", 500], ["12:00", 80]]
    server.config = FakeResponse(200, json.dumps({"version": 4, "settings": doc}).encode(), '"v4"')
    send(client, 1)
    assert settings.active().version == 0
    assert settings._read(None) is None
    server.config = FakeResponse(304)
    send(client, 2)
    send(client, 3)
    rejected = [e for e in server.events if e["kind"] == "settings.rejected"]
    assert len(rejected) == 1 and rejected[0]["detail"].startswith("humidity[0]")


def test_every_settings_request_says_what_this_pi_understands(client, server):
    doc = settings.factory_default()
    server.config = FakeResponse(200, json.dumps({"version": 3, "settings": doc}).encode(), '"v3"')
    send(client, 1)
    server.config = FakeResponse(304)
    send(client, 2)
    asked = [headers for _, path, headers in server.requests if path == "/api/pi/config"]
    assert [h["Nepenthes-Settings"] for h in asked] == ["thaw", "thaw"]


def test_settings_are_not_asked_for_unless_enabled(server, tmp_path):
    c = MacClient("https://mac.example.com", "id", "secret", str(tmp_path / "q"), pull_settings=False)
    send(c, 1)
    assert all(path != "/api/pi/config" for _, path, _ in server.requests)


def test_submit_returns_while_the_network_hangs(client, server, monkeypatch):
    monkeypatch.setattr(client, "run_once", lambda: time.sleep(5))
    start = time.monotonic()
    client.submit("{}")
    client.submit("{}")
    assert time.monotonic() - start < 1


# ── When the SD card or the server misbehaves, the Pi carries on ────────────


def test_an_unexpected_error_does_not_end_the_thread(client, monkeypatch):
    calls = []

    def run_once():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr(client, "run_once", run_once)
    for n in (1, 2):
        client.submit("{}")
        deadline = time.monotonic() + 5
        while len(calls) < n and time.monotonic() < deadline:
            time.sleep(0.01)
    assert len(calls) == 2


def test_a_queue_that_cannot_be_read_or_written(client, tmp_path):
    (tmp_path / "queue.jsonl").mkdir()  # every file operation on it fails
    assert client._read_queue() == []
    client._append_queue(["{}"])
    client._write_queue(["{}"])


def test_clearing_a_queue_that_is_already_gone(client):
    client._trim_queue()
    client._append_queue([])
    client._write_queue([])
    assert client._read_queue() == []


def test_a_refused_probe_still_means_the_server_is_there(client, server):
    server.down = True
    send(client, 1)
    server.down = False
    server.refuse = lambda cycle: cycle["n"] == 1
    send(client, 2)
    assert numbers(server) == [2]


def test_refused_settings_request_keeps_the_settings(client, server):
    server.config = FakeResponse(400, b"bad")
    send(client, 1)
    assert numbers(server) == [1] and settings.active().version == 0


@pytest.mark.parametrize("status", [500, 503, 403])
def test_a_failing_settings_route_holds_up_no_readings(client, server, caplog, status):
    server.config = FakeResponse(status)
    send(client, 1)
    send(client, 2)
    server.down = True
    send(client, 3)
    server.down = False
    send(client, 4)
    assert numbers(server) == [1, 2, 3, 4] and client._read_queue() == []
    assert caplog.text.count("No settings from the Mac server") == 1


def test_the_probe_skips_half_a_line(client, server):
    server.down = True
    send(client, 1)
    with open(client._queue_path) as f:
        good = f.read()
    with open(client._queue_path, "w") as f:
        f.write(good[:5] + "\n" + good)
    server.down = False
    send(client, 2)
    assert numbers(server) == [1, 2]


def test_no_probe_without_a_readable_queue(client):
    assert client._oldest_queued() is None
    with open(client._queue_path, "w") as f:
        f.write("{\n")
    assert client._oldest_queued() is None


def test_half_an_event_is_skipped_and_refused_events_are_dropped(client, server, monkeypatch):
    with open(events.EVENTS_PATH, "w") as f:
        f.write('{"kind": "ok"}\n{"kind": "ha')
    send(client, 1)
    assert server.events == [{"kind": "ok"}]

    events.record("pi.start", "x")
    real = server.request

    def refuse_events(method, path, body=None, headers=None):
        real(method, path, body, headers)
        if path == "/api/pi/events":
            server._res = FakeResponse(400, b"bad")

    monkeypatch.setattr(server, "request", refuse_events)
    send(client, 2)
    assert not (client._waiting or mac_client.os.path.exists(events.EVENTS_PATH + ".sending"))


def test_events_that_cannot_be_read_or_cleared(client, server, tmp_path, monkeypatch):
    (tmp_path / "events.jsonl.sending").mkdir()
    send(client, 1)
    (tmp_path / "events.jsonl.sending").rmdir()

    events.record("pi.start", "x")

    def no_remove(path):
        raise PermissionError(path)

    monkeypatch.setattr(mac_client.os, "remove", no_remove)
    send(client, 2)
    assert numbers(server) == [1, 2] and len(server.events) == 1


def test_settings_need_a_whole_version_number(client, server):
    server.config = FakeResponse(200, json.dumps({"version": True, "settings": settings.factory_default()}).encode(), '"x"')
    send(client, 1)
    assert settings.active().version == 0


def test_settings_that_cannot_be_saved_are_asked_for_again(client, server, monkeypatch):
    def full(*args):
        raise OSError("No space left on device")

    monkeypatch.setattr(settings, "save", full)
    server.config = FakeResponse(200, json.dumps({"version": 5, "settings": settings.factory_default()}).encode(), '"v5"')
    send(client, 1)
    assert settings.active().version == 0 and client._etag is None


def test_events_stop_when_the_file_is_big_or_broken(server, tmp_path, monkeypatch):
    monkeypatch.setattr(events, "MAX_BYTES", 10)
    events.record("a", "long enough")
    size = (tmp_path / "events.jsonl").stat().st_size
    events.record("b", "not added")
    assert (tmp_path / "events.jsonl").stat().st_size == size
    monkeypatch.setattr(events, "EVENTS_PATH", str(tmp_path / "missing" / "events.jsonl"))
    events.record("c", "nowhere to write")


@pytest.mark.parametrize("uptime,detail", [("42.7 1.0\n", "nepenthes started 43 s after boot"), ("", "nepenthes started")])
def test_start_says_how_long_after_boot(server, tmp_path, monkeypatch, uptime, detail):
    (tmp_path / "uptime").write_text(uptime)
    real = open
    monkeypatch.setattr("builtins.open", lambda p, *a, **k: real(tmp_path / "uptime" if p == "/proc/uptime" else p, *a, **k))
    events.record_start()
    with real(events.EVENTS_PATH) as f:
        assert json.loads(f.read())["detail"] == detail


def test_maintenance_that_would_start_later_is_refused(client, server, security_outbox):
    """It used to be accepted without an alert, and to switch the health checks off a day later."""
    doc = settings.factory_default()
    doc["maintenance_until"] = (datetime.datetime.now().astimezone() + datetime.timedelta(hours=48)).isoformat()
    server.config = FakeResponse(200, json.dumps({"version": 8, "settings": doc}).encode(), '"v8"')
    for n in range(3):
        send(client, n)
    assert settings.active().version == 0
    assert "If-None-Match" not in server.requests[-1][2]  # perhaps only our clock is behind: ask again
    assert [e["kind"] for e in events_waiting(server)].count("settings.rejected") == 1


def events_waiting(server):
    try:
        with open(events.EVENTS_PATH) as f:
            return server.events + [json.loads(line) for line in f]
    except FileNotFoundError:
        return server.events
