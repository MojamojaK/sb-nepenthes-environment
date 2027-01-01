"""The enclosure: meters, plugs, air and time. All made up; the stand-in programs (standins/) ask it what to do."""
import datetime
import json
import math
import re
import socketserver
import threading
import zoneinfo

from tests.integration.standins.clockfile import ClockFile

METERS = ["N. Meter 1", "N. Meter 2"]
PLUGS = ["N. Pump", "N. Fogger", "N. Peltier Upper", "N. Peltier Lower", "N. UV", "N. Heater", "N. ExtFan", "N. Fan"]
COOLERS = ["N. Peltier Upper", "N. Peltier Lower"]
NEED_THE_PUMP = COOLERS + ["N. UV", "N. Heater"]
ADDRESSES = {alias: f"02:00:00:00:00:{i:02X}" for i, alias in enumerate(METERS + PLUGS, 1)}
WATTS = {"N. Pump": 8.1, "N. Fogger": 6.0, "N. Peltier Upper": 55.2, "N. Peltier Lower": 54.8, "N. UV": 20.3,
         "N. Heater": 40.0, "N. ExtFan": 3.1, "N. Fan": 2.9}
TIMEZONE = zoneinfo.ZoneInfo("Asia/Tokyo")
STEP = 5.0  # seconds a scan takes


def field(kind, data):
    """One part of an advert: length, kind, data."""
    return f"{len(data) // 2 + 1:02X}{kind:02X}{data}".upper()


class World:
    def __init__(self, folder, start):
        self.start = start.replace(tzinfo=TIMEZONE).timestamp()
        self.clock_path = str(folder / "clock")
        self.clock = ClockFile(self.clock_path, self.start)
        self.change = threading.Condition(threading.RLock())
        self.on = {alias: False for alias in PLUGS}
        self.temperature = {"N. Meter 1": 16.0, "N. Meter 2": 17.0}
        self.humidity = 80.0
        self.room = lambda hour: 20 + 2 * math.sin((hour - 9) / 12 * math.pi)
        self.physics = True            # False: temperatures stay as the test sets them
        self.coolant_frozen = False
        self.unheard = set()           # devices whose adverts don't arrive
        self.fault = {}                # plug -> refuses | silent | ignores | hangs
        self.no_power = set()          # plugs that are on and draw nothing
        self.bluetooth_error = None    # (code, text) of the adapter
        self.history = []              # (time, what, detail)
        self.switched = []             # (time, plug, on)
        self.without_pump = []         # a cooler or heater that ran without the pump
        self.tries = []                # (time, plug) of every connection
        self.commands = []             # (time, program, arguments)
        self.on_command = lambda name, args: ("", 0)
        self.sequence = 0
        self._target = self.start
        self._step = STEP
        self._waiting = False
        self._era = 0
        self._last_air = self.start
        world = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                for line in self.rfile:
                    request = json.loads(line)
                    answer = getattr(world, "_" + request.pop("op"))(**request)
                    if answer is None:
                        return
                    self.wfile.write(json.dumps(answer).encode() + b"\n")

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass  # the program was stopped in the middle

        self._server = Server(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self.forget_waiting()
        self._server.shutdown()
        self._server.server_close()

    # ── For the tests ───────────────────────────────────────────────────────

    @property
    def now(self):
        return self.clock.now()

    def local(self, t=None):
        return datetime.datetime.fromtimestamp(self.now if t is None else t, TIMEZONE)

    def note(self, what, detail=""):
        with self.change:
            self.history.append((self.now, what, detail))

    def switches(self, alias=None, since=0):
        return [(t, a, on) for t, a, on in self.switched if t >= since and alias in (None, a)]

    def set(self, temperature=None, humidity=None):
        """Fixed readings: a number for both meters, or one for each."""
        with self.change:
            self.physics = False
            if temperature is not None:
                self.temperature = dict(temperature) if isinstance(temperature, dict) else dict.fromkeys(METERS, temperature)
            if humidity is not None:
                self.humidity = humidity

    def let_run(self, until, step):
        with self.change:
            self._target, self._step = until, step
            self.change.notify_all()

    def reached(self, timeout):
        """True once the program has finished its last cycle and wants to scan again."""
        with self.change:
            return self.change.wait_for(lambda: self._waiting and self.now >= self._target, timeout)

    def forget_waiting(self):
        """The program is gone: its helper must not wait for the time to go on."""
        with self.change:
            self._era += 1
            self._waiting = False
            self.change.notify_all()

    # ── Air ─────────────────────────────────────────────────────────────────

    def _breathe(self):
        seconds = self.now - self._last_air
        self._last_air = self.now
        if not self.physics:
            return
        pump = self.on["N. Pump"]
        room = self.room(self.local().hour + self.local().minute / 60)
        cooling = 0 if self.coolant_frozen or not pump else 7.0 * sum(self.on[c] for c in COOLERS)
        warming = 3.0 * self.on["N. UV"] + 5.0 * (self.on["N. Heater"] and pump)
        for meter, offset in (("N. Meter 1", 0.0), ("N. Meter 2", 0.8)):
            goal = room + offset - cooling + warming
            self.temperature[meter] += (goal - self.temperature[meter]) * (1 - math.exp(-seconds / 5400))
        goal = 100 if self.on["N. Fogger"] else 65
        goal = goal - 15 if self.on["N. ExtFan"] else goal
        self.humidity += (goal - self.humidity) * (1 - math.exp(-seconds / 5400))

    # ── Adverts (formats: SwitchBot's BLE documents for the meter and the Plug Mini) ─────────────────

    def _meter_advert(self, alias):
        t = round(self.temperature[alias], 1)
        whole, tenth = divmod(round(abs(t) * 10), 10)
        data = f"54 00 64 {tenth:02X} {(0x80 if t >= 0 else 0) | whole:02X} {min(99, round(self.humidity)):02X}"
        return field(0x01, "06") + field(0x16, "3DFD" + data.replace(" ", ""))

    def _plug_advert(self, alias):
        self.sequence = self.sequence % 255 + 1
        on = self.on[alias]
        tenths = round(WATTS[alias] * 10) if on and alias not in self.no_power else 0
        data = f"6909{ADDRESSES[alias].replace(':', '')}{self.sequence:02X}{0x80 if on else 0:02X}0432{tenths:04X}"
        return field(0x01, "06") + field(0xFF, data)

    def _scan(self):
        with self.change:
            era, self._waiting = self._era, True
            self.change.notify_all()
            self.change.wait_for(lambda: era != self._era or self.now < self._target)
            if era != self._era:
                return None
            self._waiting = False
            if self.bluetooth_error:
                return {"error": self.bluetooth_error}
            heard = [(a, self._meter_advert(a)) for a in METERS] + [(a, self._plug_advert(a)) for a in PLUGS]
            return {"adverts": [("02FFFFFFFF01", field(0x01, "1A"))]  # somebody else's device
                    + [(ADDRESSES[a].replace(":", ""), d) for a, d in heard if a not in self.unheard]}

    def _scanned(self):
        with self.change:
            self.clock.advance(self._step)
            self._breathe()
            return {}

    # ── Plugs ───────────────────────────────────────────────────────────────

    def _plug(self, address):
        return next(a for a, mac in ADDRESSES.items() if mac == address)

    def _connect(self, address):
        with self.change:
            alias = self._plug(address)
            self.tries.append((self.now, alias))
            fault = self.fault.get(alias)
            if self.bluetooth_error:
                return {"answer": "connect error: No route to host (113)"}
            if fault == "refuses":
                return {"answer": "connect error: Connection refused (111)"}
            if fault == "silent":
                self.clock.advance(31)
                return {"answer": "silent"}
            return {"answer": "ok"}

    def _describe(self, address):
        with self.change:
            if self.fault.get(self._plug(address)) == "hangs":
                self.clock.advance(31)
                return {"answer": "silent"}
            return {"answer": "ok"}

    def _write(self, address, value):
        with self.change:
            alias = self._plug(address)
            on = {"570f50010180": True, "570f50010100": False}[value]
            self._answer = "01 80" if on else "01 00"
            if self.fault.get(alias) != "ignores":
                self._breathe()
                self.on[alias] = on
                self.switched.append((self.now, alias, on))
                self.history.append((self.now, "switch", f"{alias} {'on' if on else 'off'}"))
                running = [a for a in NEED_THE_PUMP if self.on[a]]
                if running and not self.on["N. Pump"]:
                    self.without_pump.append((self.local().isoformat(), running))
            return {}

    def _read(self, address):
        with self.change:
            return {"answer": self._answer}

    # ── Programs ────────────────────────────────────────────────────────────

    def _command(self, name, args):
        with self.change:
            self.commands.append((self.now, name, args))
            self.history.append((self.now, "command", " ".join([name, *args])))
            out, code = self.on_command(name, args)
            return {"out": out, "code": code}


class Journal:
    """The system journal as journalctl shows it: it starts at the nearest entry when the cursor's own is gone."""

    def __init__(self):
        self.entries = []
        self.add("kernel", "boot")

    def add(self, source, message):
        n = self.entries[-1]["n"] + 1 if self.entries else 1
        self.entries.append({"n": n, "__CURSOR": f"c{n}", "__SEQNUM": str(n), "__SEQNUM_ID": "s",
                             "SYSLOG_IDENTIFIER": source, "MESSAGE": message})

    def show(self, args):
        options = dict(re.match(r"--([a-z-]+)=(.*)", a).groups() for a in args if "=" in a)
        found = self.entries
        if "cursor" in options:
            found = [e for e in found if e["n"] >= int(options["cursor"][1:])][:1]
        elif "after-cursor" in options:
            found = [e for e in found if e["n"] > int(options["after-cursor"][1:]) and e["SYSLOG_IDENTIFIER"] in args]
        elif "lines" in options:
            found = found[-1:]
        return "".join(json.dumps(e) + "\n" for e in found)
