import datetime
import http.server
import json
import threading

import pytest

from executors import mac_push


@pytest.fixture
def queue(tmp_path, monkeypatch):
    path = tmp_path / "mac_queue.jsonl"
    monkeypatch.setattr(mac_push, "QUEUE_PATH", str(path))
    monkeypatch.setattr(mac_push, "_last_enqueued", None)
    monkeypatch.setattr(mac_push, "_warned_config", False)
    return path


@pytest.fixture
def configured(monkeypatch):
    def set_url(url):
        monkeypatch.setattr(mac_push, "MAC_INGEST_URL", url)
        monkeypatch.setattr(mac_push, "MAC_CF_ACCESS_CLIENT_ID", "id.access")
        monkeypatch.setattr(mac_push, "MAC_CF_ACCESS_CLIENT_SECRET", "secret")
    return set_url


class _Server:
    """A local HTTP server that answers each POST with the next reply in `replies`."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "body": json.loads(body)})
                status, reply, extra = outer.replies.pop(0) if outer.replies else (200, {"ok": True}, {})
                data = json.dumps(reply).encode() if not isinstance(reply, bytes) else reply
                self.send_response(status)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/api/pi/ingest"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    servers = []

    def make(*replies):
        s = _Server(replies)
        servers.append(s)
        return s
    yield make
    for s in servers:
        s.close()


def _entry(minute):
    at = datetime.datetime(2026, 12, 19, 18, minute, tzinfo=datetime.timezone(datetime.timedelta(hours=9)))
    return mac_push.make_entry({"meters": {"v0": {"M1": {"Temperature": 25.0, "Datetime": at}}}}, now=at)


def _queued(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class TestEntry:
    def test_cycle_at_has_offset_and_mac_addresses_are_removed(self):
        at = datetime.datetime(2026, 12, 19, 18, 0, 5, tzinfo=datetime.timezone(datetime.timedelta(hours=9)))
        e = mac_push.make_entry({"meters": {"v0": {"M1": {"MacAddress": "aa:bb", "Temperature": 25.0}}}}, now=at)
        assert e["cycle_at"] == "2026-12-19T18:00:05+09:00"
        assert e["state"] == {"meters": {"v0": {"M1": {"Temperature": 25.0}}}}

    def test_datetimes_are_serialized_with_an_offset(self, queue):
        mac_push.enqueue(_entry(1))
        line = _queued(queue)[0]
        # Converted to the Pi's local time zone, always with an offset the server can place.
        sent = datetime.datetime.fromisoformat(line["state"]["meters"]["v0"]["M1"]["Datetime"])
        assert sent.utcoffset() is not None
        assert sent == datetime.datetime(2026, 12, 19, 9, 1, tzinfo=datetime.timezone.utc)


class TestTask:
    def test_off_without_url(self, queue, monkeypatch):
        monkeypatch.setattr(mac_push, "MAC_INGEST_URL", "")
        assert mac_push.task({"meters": {}}) == {}
        assert not queue.exists()

    def test_off_without_token(self, queue, monkeypatch, caplog):
        monkeypatch.setattr(mac_push, "MAC_INGEST_URL", "https://example.invalid/api/pi/ingest")
        monkeypatch.setattr(mac_push, "MAC_CF_ACCESS_CLIENT_ID", "")
        monkeypatch.setattr(mac_push, "MAC_CF_ACCESS_CLIENT_SECRET", "")
        mac_push.task({"meters": {}})
        mac_push.task({"meters": {}})
        assert not queue.exists()
        assert sum("service token is missing" in r.message for r in caplog.records) == 1

    def test_queues_at_most_once_a_minute_and_returns_nothing(self, queue, configured, monkeypatch):
        configured("http://127.0.0.1:9/api/pi/ingest")
        monkeypatch.setattr(mac_push, "_ensure_thread", lambda: None)
        clock = [1000.0]
        monkeypatch.setattr(mac_push.time, "monotonic", lambda: clock[0])
        assert mac_push.task({"a": 1}) == {}
        clock[0] += 30
        mac_push.task({"a": 2})
        clock[0] += 31
        mac_push.task({"a": 3})
        assert [e["state"]["a"] for e in _queued(queue)] == [1, 3]

    def test_queue_keeps_only_the_newest(self, queue, monkeypatch):
        monkeypatch.setattr(mac_push, "MAX_QUEUE", 3)
        for m in range(5):
            mac_push.enqueue(_entry(m))
        assert [e["cycle_at"][11:16] for e in _queued(queue)] == ["18:02", "18:03", "18:04"]


class TestSend:
    def test_sends_oldest_first_in_batches_with_the_token(self, queue, configured, server, monkeypatch):
        s = server()
        configured(s.url)
        monkeypatch.setattr(mac_push, "BATCH", 2)
        for m in range(3):
            mac_push.enqueue(_entry(m))
        assert mac_push.send_pending() is True
        assert [len(r["body"]["cycles"]) for r in s.requests] == [2, 1]
        assert s.requests[0]["body"]["cycles"][0]["cycle_at"] == "2026-12-19T18:00:00+09:00"
        assert s.requests[0]["headers"]["cf-access-client-id"] == "id.access"
        assert s.requests[0]["headers"]["cf-access-client-secret"] == "secret"
        assert _queued(queue) == []

    def test_keeps_the_queue_on_server_error(self, queue, configured, server):
        s = server((503, {"error": "NOT_CONFIGURED"}, {}))
        configured(s.url)
        mac_push.enqueue(_entry(0))
        assert mac_push.send_pending() is False
        assert len(_queued(queue)) == 1

    def test_keeps_the_queue_when_access_refuses(self, queue, configured, server):
        s = server((403, b"Forbidden", {}))
        configured(s.url)
        mac_push.enqueue(_entry(0))
        assert mac_push.send_pending() is False
        assert len(_queued(queue)) == 1

    def test_a_redirect_to_a_login_page_is_not_success(self, queue, configured, server):
        login = server((200, b"<html>login</html>", {}))
        s = server((302, b"", {"Location": login.url}))
        configured(s.url)
        mac_push.enqueue(_entry(0))
        assert mac_push.send_pending() is False
        assert login.requests == []
        assert len(_queued(queue)) == 1

    def test_a_200_that_is_not_the_servers_ok_is_not_success(self, queue, configured, server):
        s = server((200, b"<html>not json</html>", {}))
        configured(s.url)
        mac_push.enqueue(_entry(0))
        assert mac_push.send_pending() is False
        assert len(_queued(queue)) == 1

    def test_drops_a_batch_the_server_refuses_as_malformed(self, queue, configured, server, monkeypatch):
        s = server((400, {"error": "BAD_REQUEST"}, {}))
        configured(s.url)
        monkeypatch.setattr(mac_push, "BATCH", 1)
        mac_push.enqueue(_entry(0))
        mac_push.enqueue(_entry(1))
        assert mac_push.send_pending() is True
        assert len(s.requests) == 2
        assert _queued(queue) == []

    def test_network_failure_keeps_the_queue(self, queue, configured):
        configured("http://127.0.0.1:9/api/pi/ingest")  # nothing listens on port 9
        mac_push.enqueue(_entry(0))
        assert mac_push.send_pending() is False
        assert len(_queued(queue)) == 1

    def test_cycles_added_while_sending_are_kept(self, queue, configured, server, monkeypatch):
        s = server()
        configured(s.url)
        mac_push.enqueue(_entry(0))
        real_post = mac_push.post

        def post_and_enqueue(lines):
            result = real_post(lines)
            mac_push.enqueue(_entry(1))
            monkeypatch.setattr(mac_push, "post", real_post)
            return result
        monkeypatch.setattr(mac_push, "post", post_and_enqueue)
        assert mac_push.send_pending() is True
        assert [r["body"]["cycles"][0]["cycle_at"][11:16] for r in s.requests] == ["18:00", "18:01"]
        assert _queued(queue) == []


class TestHelpers:
    def test_default_turns_other_objects_into_text(self):
        assert mac_push.default(42) == "42"

    def test_scrub_reaches_into_lists(self):
        assert mac_push._scrub([{"MacAddress": "aa", "a": 1}]) == [{"a": 1}]

    def test_cycle_at_of_a_broken_line_is_none(self):
        assert mac_push._cycle_at("not json") is None
        assert mac_push._cycle_at("[]") is None


class TestSender:
    def test_step_waits_less_after_success_and_backs_off_after_failure(self, monkeypatch):
        mac_push._wake.set()
        monkeypatch.setattr(mac_push, "send_pending", lambda: True)
        assert mac_push._step(240) == mac_push.INTERVAL_SECONDS
        mac_push._wake.set()
        monkeypatch.setattr(mac_push, "send_pending", lambda: False)
        assert mac_push._step(240) == 480
        mac_push._wake.set()
        assert mac_push._step(480) == mac_push.MAX_BACKOFF_SECONDS
        assert not mac_push._wake.is_set()

    def test_step_survives_an_unexpected_error(self, monkeypatch, caplog):
        def boom():
            raise RuntimeError("disk")
        mac_push._wake.set()
        monkeypatch.setattr(mac_push, "send_pending", boom)
        assert mac_push._step(60) == 120
        assert any("sender error" in r.message for r in caplog.records)

    def test_one_sender_thread_is_started(self, monkeypatch):
        ran = threading.Event()
        release = threading.Event()

        def fake_run():
            ran.set()
            release.wait(5)
        monkeypatch.setattr(mac_push, "_thread", None)
        monkeypatch.setattr(mac_push, "_run", fake_run)
        mac_push._ensure_thread()
        first = mac_push._thread
        mac_push._ensure_thread()
        assert mac_push._thread is first
        assert ran.wait(5) and first.daemon
        release.set()
        first.join(5)

    def test_task_starts_the_sender_and_wakes_it(self, queue, configured, monkeypatch):
        configured("http://127.0.0.1:9/api/pi/ingest")
        started = []
        monkeypatch.setattr(mac_push, "_ensure_thread", lambda: started.append(True))
        mac_push._wake.clear()
        mac_push.task({"a": 1})
        assert started == [True] and mac_push._wake.is_set()
        mac_push._wake.clear()

    def test_a_queue_error_does_not_reach_the_control_loop(self, queue, configured, monkeypatch, caplog):
        configured("http://127.0.0.1:9/api/pi/ingest")

        def broken(entry):
            raise OSError("read-only file system")
        monkeypatch.setattr(mac_push, "enqueue", broken)
        assert mac_push.task({"a": 1}) == {}
        assert any("queue error" in r.message for r in caplog.records)
