"""Talks to the Mac server (nepenthes-server) from its own thread, so the control loop never waits for it.

Once a minute it sends the readings and events and, if enabled, asks for new settings. All requests go
out through Cloudflare with an Access service token. While the Mac can't be reached, readings wait on the
SD card (24 hours of them, oldest dropped first) and are sent oldest first when it is back. The server
stores a cycle sent twice only once, so sending again after a crash is safe.
"""
import datetime
import http.client
import json
import logging
import os
import threading
import urllib.parse
from collections import deque

from config import settings
from helpers import events, security_alerts

logger = logging.getLogger(__name__)

TIMEOUT = 20
BATCH = 50
MAX_QUEUED = 1440       # 24 hours at one a minute
TRIM_SLACK = 60         # rewrite the queue file only once it is this much over
MAX_BATCHES = 10        # per run, so a long queue can't keep the radio busy
EVENTS_PER_REQUEST = 200
# Additions to the settings this Pi understands. The server offers them only after it has seen this: a document
# with something unknown in it would be refused whole.
SETTINGS_SUPPORT = {"Nepenthes-Settings": "thaw"}


class Unreachable(Exception):
    """The Mac, the tunnel or Access didn't take the request; try again next minute."""


class ErrorAnswer(Unreachable):
    """An answer came, but not a usable one: HTTP 5xx, or Access said no."""


class Refused(Exception):
    """The server understood the request and won't ever take this body."""


class MacClient:
    def __init__(self, url, client_id, client_secret, queue_path, pull_settings=False):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("MAC_INGEST_URL must be an https URL")
        self._host = parsed.hostname
        self._port = parsed.port or 443
        self._headers = {
            "CF-Access-Client-Id": client_id,
            "CF-Access-Client-Secret": client_secret,
            "User-Agent": "nepenthes-pi/1.0",
        }
        self._queue_path = queue_path
        self._pull_settings = pull_settings
        self._waiting = deque(maxlen=MAX_QUEUED)
        self._wake = threading.Event()
        self._thread = None
        self._etag = None
        self._too_far_ahead = None
        self._reachable = None
        self._settings_failed = False

    # ── Called by the control loop ──────────────────────────────────────────

    def submit(self, cycle_json):
        """Hand over one cycle (a JSON string). Returns at once."""
        self._waiting.append(cycle_json)
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name="mac-client", daemon=True)
            self._thread.start()
        self._wake.set()

    # ── Own thread ──────────────────────────────────────────────────────────

    def _loop(self):
        while True:
            self._wake.wait()
            self._wake.clear()
            try:
                self.run_once()
            except Exception:
                logger.exception("Unexpected error in the Mac client")

    def run_once(self):
        new = []
        while self._waiting:
            new.append(self._waiting.popleft())
        conn = http.client.HTTPSConnection(self._host, self._port, timeout=TIMEOUT)
        try:
            self._send_cycles(conn, new)
            self._send_events(conn)
            if self._pull_settings:
                self._fetch_settings(conn)
            self._note(True)
        except Unreachable as e:
            self._note(False, e)
        finally:
            conn.close()

    def _note(self, reachable, why=None):
        if reachable != self._reachable:
            if reachable:
                logger.info("Mac server reachable")
            else:
                logger.warning("Mac server not reachable, readings are queued: %s", why)
        self._reachable = reachable

    def _request(self, conn, method, path, body=None, headers=None):
        try:
            conn.request(method, path, body=None if body is None else body.encode("utf-8"), headers={
                **self._headers, **({} if body is None else {"Content-Type": "application/json"}), **(headers or {})})
            res = conn.getresponse()
            data = res.read()
        except (OSError, http.client.HTTPException) as e:
            raise Unreachable(f"{type(e).__name__}: {e}") from None
        if res.status in (400, 413):
            raise Refused(f"HTTP {res.status} {data[:200]!r}")
        if res.status not in (200, 204, 304):
            raise ErrorAnswer(f"HTTP {res.status}")
        return res, data

    # Readings

    def _post_cycles(self, conn, cycles):
        """Send cycles; one the server refuses is dropped, so it can't hold up the rest."""
        try:
            self._request(conn, "POST", "/api/pi/ingest", '{"cycles":[' + ",".join(cycles) + "]}")
        except Refused as e:
            if len(cycles) == 1:
                logger.error("Mac server refused a cycle, dropping it: %s", e)
                return
            half = len(cycles) // 2
            self._post_cycles(conn, cycles[:half])
            self._post_cycles(conn, cycles[half:])

    def _send_cycles(self, conn, new):
        if self._reachable is False:
            # Reading a day's queue is slow on a Pi Zero, so first see whether the oldest reading is taken. It goes out
            # again with the rest, which is safe. Asking another path would say nothing about this one.
            self._append_queue(new)
            new = []
            self._trim_queue()
            oldest = self._oldest_queued()
            if oldest:
                try:
                    self._request(conn, "POST", "/api/pi/ingest", '{"cycles":[' + oldest + "]}")
                except Refused:
                    pass
        queued = self._read_queue()
        pending = queued + new
        sent = 0
        try:
            for _ in range(MAX_BATCHES):
                if sent >= len(pending):
                    break
                batch = pending[sent:sent + BATCH]
                self._post_cycles(conn, batch)
                sent += len(batch)
        finally:
            left = pending[sent:]
            if sent == 0 and len(left) <= MAX_QUEUED + TRIM_SLACK:
                self._append_queue(new)
            elif left or queued:
                self._write_queue(left[-MAX_QUEUED:])

    def _oldest_queued(self):
        try:
            with open(self._queue_path, encoding="utf-8") as f:
                for line in f:
                    try:
                        json.loads(line)
                        return line.strip()
                    except ValueError:
                        pass
        except (OSError, ValueError):
            pass
        return None

    def _read_queue(self):
        try:
            with open(self._queue_path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            logger.error("Can't read the queue: %s", e)
            return []
        good = []
        for line in lines:
            try:  # a power cut can leave half a line
                json.loads(line)
                good.append(line)
            except ValueError:
                pass
        return good

    def _append_queue(self, cycles):
        if not cycles:
            return
        try:
            with open(self._queue_path, "a", encoding="utf-8") as f:
                f.write("".join(c + "\n" for c in cycles))
        except OSError as e:
            logger.error("Can't queue readings: %s", e)

    def _trim_queue(self):
        try:
            with open(self._queue_path, "rb") as f:
                count = sum(1 for _ in f)
        except OSError:
            return
        if count > MAX_QUEUED + TRIM_SLACK:
            self._write_queue(self._read_queue()[-MAX_QUEUED:])

    def _write_queue(self, cycles):
        try:
            if not cycles:
                os.remove(self._queue_path)
                return
            tmp = self._queue_path + ".new"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("".join(c + "\n" for c in cycles))
            os.replace(tmp, self._queue_path)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.error("Can't save the queue: %s", e)

    # Events

    def _send_events(self, conn):
        sending = events.EVENTS_PATH + ".sending"
        try:
            if not os.path.exists(sending):
                if not os.path.exists(events.EVENTS_PATH):
                    return
                with events.locked():  # nobody may still be writing to it
                    os.replace(events.EVENTS_PATH, sending)
            batch = []
            with open(sending, encoding="utf-8") as f:
                for line in f:
                    try:
                        batch.append(json.loads(line))
                    except ValueError:
                        pass
        except (OSError, ValueError) as e:
            logger.error("Can't read events: %s", e)
            return
        for i in range(0, len(batch), EVENTS_PER_REQUEST):
            try:
                self._request(conn, "POST", "/api/pi/events", json.dumps({"events": batch[i:i + EVENTS_PER_REQUEST]}))
            except Refused as e:
                logger.error("Mac server refused events, dropping them: %s", e)
        try:
            os.remove(sending)
        except OSError as e:
            logger.error("Can't clear sent events: %s", e)

    # Settings

    @staticmethod
    def _report_change(before, after):
        """Tell the owner past the Mac too: whoever takes the Mac over could change the settings from there."""
        security_alerts.record("settings.changed", f"v{before.version} -> v{after.version}", alert=False)
        if after.maintenance_until != before.maintenance_until and after.in_maintenance(datetime.datetime.now()):
            security_alerts.record("maintenance.started",
                                   f"until {after.maintenance_until:%Y-%m-%d %H:%M}: no health checks or updates")

    def _fetch_settings(self, conn):
        try:
            res, data = self._request(conn, "GET", "/api/pi/config",
                                      headers={**SETTINGS_SUPPORT, **({"If-None-Match": self._etag} if self._etag else {})})
        except Refused as e:
            logger.error("Mac server refused the settings request: %s", e)
            return
        except ErrorAnswer as e:
            # The readings just got through, so this is about the settings only: no new ones this time
            if not self._settings_failed:
                logger.warning("No settings from the Mac server, keeping v%s: %s", settings.active().version, e)
            self._settings_failed = True
            return
        self._settings_failed = False
        if res.status != 200:
            return
        etag = res.getheader("ETag")
        try:
            body = json.loads(data)
            version, doc = body["version"], body["settings"]
            if isinstance(version, bool) or not isinstance(version, int):
                raise ValueError("version: must be a whole number")
            if version != settings.active().version:
                # Check before it replaces the copy on the card
                settings.Settings(doc, version).check_ahead(datetime.datetime.now())
                settings.save(doc, version)
                before = settings.active()
                self._report_change(before, settings.apply(doc, version))
                logger.info("Settings v%s in use", version)
                events.record("settings.applied", f"v{version}")
        except OSError as e:
            logger.error("Can't save settings, trying again: %s", e)
            return
        except settings.TooFarAhead as e:
            if etag != self._too_far_ahead:  # once per version; asked for again every minute
                logger.error("Settings v%s refused for now: %s", version, e)
                events.record("settings.rejected", f"{e}"[:500])
            self._too_far_ahead = etag
            return
        except (ValueError, KeyError, TypeError) as e:
            logger.error("Settings refused, keeping v%s: %s", settings.active().version, e)
            events.record("settings.rejected", f"{e}"[:500])
        # Also after a refusal: the same version won't get any better, so wait for the next one.
        self._etag = etag
