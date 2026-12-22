import json
import os

import pytest

from executors import key_watch


class FakeServer:
    def __init__(self):
        self.status, self.fail, self.requests = 204, None, []

    def __call__(self, host, port, timeout):
        self.where = (host, port, timeout)
        return self

    def request(self, method, path, body=None, headers=None):
        if self.fail:
            raise self.fail
        self.requests.append((method, path, json.loads(body), headers))

    def getresponse(self):
        return self

    def read(self):
        return b""

    def close(self):
        pass


@pytest.fixture
def server(monkeypatch, tmp_path):
    s = FakeServer()
    s.watched = tmp_path / "watch_ok.json"
    s.watched.touch()
    monkeypatch.setattr(key_watch, "WATCH_OK_PATH", str(s.watched))
    monkeypatch.setattr(key_watch, "_unwatched", False)
    monkeypatch.setattr(key_watch.http.client, "HTTPSConnection", s)
    monkeypatch.setattr(key_watch, "KEY_WATCH_URL", "https://watch.example.com/beat")
    monkeypatch.setattr(key_watch, "KEY_WATCH_TOKEN", "t0ken")
    monkeypatch.setattr(key_watch, "_last", None)
    monkeypatch.setattr(key_watch, "_failing", False)
    clock = [1000.0]
    monkeypatch.setattr(key_watch.time, "monotonic", lambda: clock[0])
    s.clock = clock
    return s


def beat():
    assert key_watch.task({}) == {}
    if key_watch._thread:
        key_watch._thread.join(5)


def test_beats_with_its_name_and_token(server):
    beat()
    method, path, body, headers = server.requests[0]
    assert (method, path, server.where) == ("POST", "/beat", ("watch.example.com", 443, key_watch.TIMEOUT))
    assert list(body["beats"]) == ["nepenthes-pi"] and body["beats"]["nepenthes-pi"][-6] in "+-"
    assert headers["Authorization"] == "Bearer t0ken"


def test_at_most_every_five_minutes(server):
    beat()
    server.clock[0] += key_watch.BEAT_EVERY - 1
    beat()
    assert len(server.requests) == 1
    server.clock[0] += 1
    beat()
    assert len(server.requests) == 2


def test_never_waits_for_a_beat_on_its_way(server):
    key_watch._sending.acquire()
    try:
        key_watch._thread = None
        beat()
    finally:
        key_watch._sending.release()
    assert server.requests == [] and key_watch._last is None


def test_nothing_without_url_or_token(server, monkeypatch):
    monkeypatch.setattr(key_watch, "KEY_WATCH_TOKEN", "")
    key_watch._thread = None
    beat()
    assert server.requests == []


@pytest.mark.parametrize("problem", ["status", "network", "url"])
def test_failure_is_logged_once_and_never_raises(server, monkeypatch, caplog, problem):
    if problem == "status":
        server.status = 401
    elif problem == "network":
        server.fail = OSError("no route")
    else:
        monkeypatch.setattr(key_watch, "KEY_WATCH_URL", "http://watch.example.com/beat")
    for _ in range(2):
        beat()
        server.clock[0] += key_watch.BEAT_EVERY
    assert len([r for r in caplog.records if "beat failed" in r.message]) == 1
    server.status, server.fail = 204, None
    monkeypatch.setattr(key_watch, "KEY_WATCH_URL", "https://watch.example.com")
    beat()
    assert "takes the beats again" in caplog.text and server.requests[-1][1] == "/beat"


def test_no_beat_while_nobody_watches_the_logins(server, caplog):
    """Whoever stops cron stops the alerts and the restarts; key-watch has to notice."""
    os.utime(server.watched, (1, 1))
    beat()
    server.watched.unlink()
    beat()
    assert server.requests == []
    assert len([r for r in caplog.records if "watch the logins" in r.message]) == 1
    server.watched.touch()
    beat()
    assert len(server.requests) == 1
