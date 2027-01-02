"""The other side of the network, on this machine: AWS IoT, the Mac server, key-watch and SwitchBot's device list."""
import json
import re
import socket
import ssl
import struct
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLIENTS = {"nepenthes-test", "basicPubSub"}  # the names the certificate's policy allows
TOPIC = "test/nepenthes"


def make_certificates(folder):
    """A certificate authority for this run, a server and a client certificate."""
    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)
    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "30",
            "-subj", "/CN=test world", "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign",
            "-addext", "subjectKeyIdentifier=hash")
    for name, usage in (("server", "serverAuth"), ("client", "clientAuth")):
        (folder / f"{name}.ext").write_text(f"authorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\nextendedKeyUsage={usage}\nsubjectAltName=DNS:localhost,DNS:api.switch-bot.com,IP:127.0.0.1\n")
        openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{name}.key", "-out", f"{name}.csr", "-subj", "/CN=localhost")
        openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-days", "30",
                "-extfile", f"{name}.ext", "-out", f"{name}.pem")
    return folder


class Aws:
    """An MQTT 3.1.1 broker that knows as much as the Pi uses. It answers only what it understands."""

    def __init__(self, world, certificates):
        self.world = world
        self.messages = []       # (time, client, content)
        self.clients = []        # every connection's client name
        self.silent = False      # takes messages and never answers
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(certificates / "server.pem", certificates / "server.key")
        self._context.load_verify_locations(certificates / "ca.pem")
        self._context.verify_mode = ssl.CERT_OPTIONAL if sys.platform == "darwin" else ssl.CERT_REQUIRED
        self._socket = None
        self.port = None
        self.up()

    def up(self):
        self._socket = socket.create_server(("127.0.0.1", self.port or 0))
        self.port = self._socket.getsockname()[1]
        threading.Thread(target=self._accept, args=(self._socket,), daemon=True).start()

    def down(self):
        """Nobody listens any more."""
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # a Mac refuses this for a listening socket
        self._socket.close()

    def states(self, since=0):
        return [(t, m) for t, _, m in self.messages if t >= since and "should_heartbeat" in m]

    def notices(self, kind=None, since=0, name="security_alert"):
        found = [n for t, _, m in self.messages if t >= since for n in m.get(name, [])]
        return [n for n in found if kind in (None, n["kind"])]

    def _accept(self, listener):
        while True:
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(raw,), daemon=True).start()

    def _serve(self, raw):
        try:
            with self._context.wrap_socket(raw, server_side=True) as connection:
                self._talk(connection, connection.makefile("rb"))
        except (OSError, EOFError, struct.error):
            pass

    @staticmethod
    def _packet(stream):
        first = stream.read(1)
        if not first:
            raise EOFError
        length = shift = 0
        while True:
            byte = stream.read(1)[0]
            length |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return first[0], stream.read(length)

    @staticmethod
    def _length(n):
        out = b""
        while True:
            n, digit = n >> 7, n & 127
            out += bytes([digit | (128 if n else 0)])
            if not n:
                return out

    def _talk(self, connection, stream):
        client, subscribed = None, False
        while True:
            head, body = self._packet(stream)
            kind = head >> 4
            if kind == 1:      # CONNECT
                size = struct.unpack_from(">H", body, 10)[0]
                client = body[12:12 + size].decode()
                self.clients.append(client)
                if client not in CLIENTS:
                    return     # AWS closes the connection
                connection.sendall(b"\x20\x02\x01\x00")  # "session present", as the Pi's log shows
            elif kind == 8:    # SUBSCRIBE
                subscribed = TOPIC.encode() in body
                connection.sendall(b"\x90\x03" + body[:2] + b"\x00")
            elif kind == 3:    # PUBLISH
                size = struct.unpack_from(">H", body)[0]
                topic, rest, quality = body[2:2 + size].decode(), body[2 + size:], head >> 1 & 3
                number, payload = (rest[:2], rest[2:]) if quality else (b"", rest)
                if topic != TOPIC:
                    return
                if self.silent:
                    continue
                content = json.loads(payload)
                with self.world.change:
                    self.messages.append((self.world.now, client, content))
                    for notice in content.get("security_alert", []):
                        self.world.note("owner told", f"{notice['kind']}: {notice['detail']}")
                if number:
                    connection.sendall(b"\x40\x02" + number)
                if subscribed:
                    data = struct.pack(">H", size) + topic.encode() + payload
                    connection.sendall(b"\x30" + self._length(len(data)) + data)
            elif kind == 12:   # PINGREQ
                connection.sendall(b"\xd0\x00")
            elif kind == 14:   # DISCONNECT
                return


class Https:
    """One web server; `answer(method, path, headers, body)` gives (status, content or None, headers)."""

    def __init__(self, certificates, answer):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _do(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                status, content, headers = answer(self.command, self.path, self.headers, body)
                data = b"" if content is None else json.dumps(content).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                if status not in (204, 304):
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _do

            def log_message(self, *args):
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificates / "server.pem", certificates / "server.key")
        self._server = Server(("127.0.0.1", 0), Handler)
        self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


class Mac:
    """nepenthes-server's /api/pi/*. Answers as in its src/server.mjs and src/ingest.mjs."""

    TOKEN = {"CF-Access-Client-Id": "made-up-id", "CF-Access-Client-Secret": "made-up-secret"}

    def __init__(self, world, certificates):
        self.world = world
        self.cycles, self.events = [], []
        self.settings = None      # (version, document)
        self.config_status = None  # the same for the settings only
        self.status = None        # answer everything with this instead (530: Cloudflare can't reach the Mac)
        self.refused = 0
        self.https = Https(certificates, self._answer)

    def _answer(self, method, path, headers, body):
        with self.world.change:
            if self.status:
                return self.status, {"error": "made up"}, {}
            if any(headers.get(name) != value for name, value in self.TOKEN.items()):
                self.refused += 1
                return 403, {"error": "FORBIDDEN"}, {}
            if (method, path) == ("POST", "/api/pi/ingest"):
                cycles = json.loads(body)["cycles"]
                if not all(re.search(r"T\d\d:\d\d.*[+-]\d\d:\d\d$", c["cycle_at"]) for c in cycles):
                    return 400, {"error": "BAD_REQUEST", "message": "cycle_at"}, {}
                known = {c["cycle_at"] for c in self.cycles}  # one sent twice is stored once
                self.cycles += [c for c in cycles if c["cycle_at"] not in known]
                return 200, {"ok": True, "stored": len(cycles)}, {}
            if (method, path) == ("POST", "/api/pi/events"):
                events = json.loads(body)["events"]
                self.events += events
                return 200, {"ok": True, "stored": len(events)}, {}
            if (method, path) == ("GET", "/api/pi/config"):
                if self.config_status:
                    return self.config_status, {"error": "made up"}, {}
                if self.settings is None:
                    return 204, None, {}
                version, document = self.settings
                tag = f'"v{version}"'
                if headers.get("If-None-Match") == tag:
                    return 304, None, {"ETag": tag}
                return 200, {"version": version, "settings": document}, {"ETag": tag}
            return 404, {"error": "NOT_FOUND"}, {}


class KeyWatch:
    TOKEN = "made-up-beat-token"

    def __init__(self, world, certificates):
        self.beats = []

        def answer(method, path, headers, body):
            if headers.get("Authorization") != f"Bearer {self.TOKEN}":
                return 401, {"error": "unauthorized"}, {}
            with world.change:
                self.beats.append((world.now, json.loads(body)["beats"]))
            return 204, None, {}
        self.https = Https(certificates, answer)


class SwitchBot:
    """GET /v1.1/devices, as SwitchBot's API document describes it."""

    TOKEN = "made-up-token"

    def __init__(self, world, certificates, devices):
        self.devices = devices
        self.asked = 0

        def answer(method, path, headers, body):
            self.asked += 1
            if headers.get("Authorization") != self.TOKEN or not headers.get("sign"):
                return 401, {"message": "Unauthorized"}, {}
            return 200, {"statusCode": 100, "message": "success",
                         "body": {"deviceList": self.devices, "infraredRemoteList": []}}, {}
        self.https = Https(certificates, answer)
