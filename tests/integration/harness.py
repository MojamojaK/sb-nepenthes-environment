"""A made-up Pi: a copy of this project in a temporary folder, its programs as real processes, and nothing real around it."""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from tests.integration import cloud
from tests.integration.world import ADDRESSES, METERS, PLUGS, STEP, Journal, World

PROJECT = Path(__file__).resolve().parents[2]
STANDINS = Path(__file__).resolve().parent / "standins"
PROGRAMS = ["sudo", "tmux", "uv", "pgrep", "ps", "find", "journalctl", "hciconfig", "logger", "reboot"]
PATIENCE = 90  # real seconds without progress

# A Mac can forbid a process and all its children the network, sudo and the home folder.
SANDBOX = """(version 1)
(allow default)
(deny network*)
(allow network-bind network-inbound (local ip "localhost:*"))
(allow network-outbound (remote ip "localhost:*"))
(deny process-exec (literal "/usr/bin/sudo") (literal "/sbin/reboot") (literal "/sbin/shutdown"))
(deny file-write* (subpath "{home}"))
"""


def device_list():
    return {"meters": {"v0": {a: {"MacAddress": ADDRESSES[a]} for a in METERS}},
            "plugs": {"v0": {a: {"MacAddress": ADDRESSES[a]} for a in PLUGS}}}


class Pi:
    def __init__(self, folder, certificates, start, **env):
        self.folder, self.root, self.bin = folder, folder / "nepenthes", folder / "bin"
        self.world = World(folder, start)
        self.aws = cloud.Aws(self.world, certificates)
        self.mac = cloud.Mac(self.world, certificates)
        self.key_watch = cloud.KeyWatch(self.world, certificates)
        self.switchbot = cloud.SwitchBot(self.world, certificates, [
            {"deviceId": ADDRESSES[a].replace(":", ""), "deviceName": a, "enableCloudService": True, "hubDeviceId": "",
             "deviceType": "MeterPlus" if a in METERS else "Plug Mini (JP)"} for a in METERS + PLUGS]
            + [{"deviceId": "02FFFFFFFF02", "deviceName": "Somebody's lamp", "deviceType": "Plug Mini (JP)",
                "enableCloudService": True, "hubDeviceId": ""}])
        self.journal = Journal()
        self.process, self.started, self.output = None, None, folder / "output.txt"
        self.reboots = 0
        self.world.on_command = self._command
        self._copy_project()
        self._make_programs()
        settings = {
            "MQTT_ENDPOINT": "localhost", "MQTT_PORT": self.aws.port, "MQTT_CLIENT_ID": "nepenthes-test",
            "MQTT_TOPIC": cloud.TOPIC, "MQTT_CERT_PATH": certificates / "client.pem",
            "MQTT_KEY_PATH": certificates / "client.key", "MQTT_CA_PATH": certificates / "ca.pem",
            "MQTT_HEARTBEAT_ONLY": 1,
            "MAC_INGEST_URL": f"https://localhost:{self.mac.https.port}", "MAC_SETTINGS": 1,
            "MAC_CF_ACCESS_CLIENT_ID": cloud.Mac.TOKEN["CF-Access-Client-Id"],
            "MAC_CF_ACCESS_CLIENT_SECRET": cloud.Mac.TOKEN["CF-Access-Client-Secret"],
            "KEY_WATCH_URL": f"https://localhost:{self.key_watch.https.port}/beat", "KEY_WATCH_TOKEN": cloud.KeyWatch.TOKEN,
            "NEPENTHES_SCRIPT_PATH": self.root / "nepenthes.py", **env}
        (self.root / ".env").write_text("".join(f"{k}={v}\n" for k, v in settings.items()))
        home = folder / "home"
        home.mkdir()
        # Only this: nothing of the caller's environment, which may hold real values
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(home), "TZ": "Asia/Tokyo", "LANG": "en_US.UTF-8",
            "SSL_CERT_FILE": str(certificates / "ca.pem"), "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
            "PYTHONDONTWRITEBYTECODE": "1", "WORLD_CLOCK": self.world.clock_path, "WORLD_PORT": str(self.world.port),
            "WORLD_BIN": str(self.bin), "WORLD_SWITCHBOT_PORT": str(self.switchbot.https.port)}
        self.save("device_config.json", device_list())

    def _copy_project(self):
        files = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "*.py"],
                               cwd=PROJECT, capture_output=True, text=True, check=True).stdout.split("\0")
        for name in files:
            if name and not name.startswith("tests/") and (PROJECT / name).exists():
                (self.root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(PROJECT / name, self.root / name)
        (self.root / "data").mkdir()

    def _make_programs(self):
        self.bin.mkdir()
        def write(name, script, *args):
            path = self.bin / name
            path.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I -S "{STANDINS / script}" {" ".join(args)} "$@"\n')
            path.chmod(0o755)
        write("bluepy-helper", "bluepy_helper.py")
        write("gatttool", "gatttool.py")
        for name in PROGRAMS:
            write(name, "command.py", name)

    def _command(self, name, args):
        """What the programs healthcheck and auto_update start would do and say."""
        if name == "sudo" and args == ["reboot"]:
            self.reboots += 1
        if name == "journalctl":
            return self.journal.show(args), 0
        if name == "tmux" and args[0] == "list-panes":
            return (f"{self.process.pid}\n", 0) if self.running() else ("", 1)
        if name == "tmux" and args[0] == "new-session":
            assert args[1:] == ["-d", "-s", "nep-session", "uv", "run", str(self.root / "nepenthes.py")], args
            self.start()
        if name == "pgrep":
            return "", 1
        if name == "ps":
            return f"{int(self.world.now - self.started)}\n", 0
        return "", 0

    # ── Files ───────────────────────────────────────────────────────────────

    def data(self, name):
        return self.root / "data" / name

    def save(self, name, value):
        self.data(name).write_text(json.dumps(value))

    def load(self, name):
        return json.loads(self.data(name).read_text())

    def log(self, name="nepenthes"):
        return "".join(p.read_text() for p in sorted(self.root.glob(f"data/{name}.log*"), key=lambda p: (p.name == f"{name}.log", p.name)))

    def states(self):
        """Every cycle's full state, as nepenthes_state.log has it."""
        text, decoder, found, at = self.log("nepenthes_state"), json.JSONDecoder(), [], 0
        while (at := text.find("{", at)) >= 0:
            state, at = decoder.raw_decode(text, at)
            found.append(state)
        return found

    def state(self):
        return self.states()[-1]

    # ── Programs ────────────────────────────────────────────────────────────

    def command_line(self, *command):
        if sys.platform == "darwin":
            return ["/usr/bin/sandbox-exec", "-p", SANDBOX.format(home=Path.home()), *command]
        return list(command)

    def python(self, script, *args):
        return self.command_line(sys.executable, str(STANDINS / "launch.py"), str(script), *map(str, args))

    def running(self):
        return self.process is not None and self.process.poll() is None

    def start(self):
        """What healthcheck's `tmux new-session ... uv run nepenthes.py` does."""
        assert not self.running()
        with open(self.output, "a") as out:
            self.process = subprocess.Popen(self.python(self.root / "nepenthes.py"), cwd=self.root, env=self.env,
                                            stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
        self.started = self.world.now
        self.world.note("nepenthes started")
        return self

    def boot(self):
        """As after switching on: cron runs healthcheck, which starts nepenthes."""
        self.cron()
        assert self.running(), "healthcheck didn't start nepenthes"
        return self

    def kill(self):
        """As a power cut does: at once, in the middle of whatever it was doing."""
        if self.process is not None:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait()
            self.world.forget_waiting()
            self.world.note("nepenthes killed")

    def run(self, minutes=0, hours=0, until=None, step=STEP, cron=None):
        """Lets the time go on. `step` is how long a scan takes; `cron` runs healthcheck every so many minutes."""
        end = self.world.now + minutes * 60 + hours * 3600
        if until is not None:
            end = until
        while self.world.now < end:
            self._run_until(min(end, self.world.now + cron * 60) if cron else end, step)
            if cron:
                self.cron()
        return self

    def _run_until(self, end, step):
        self.world.let_run(end, step)
        seen, since = self.world.now, time.monotonic()
        while not self.world.reached(0.5):
            if not self.running():
                raise AssertionError("nepenthes ended by itself:\n" + self.output.read_text()[-3000:])
            if self.world.now != seen:
                seen, since = self.world.now, time.monotonic()
            if time.monotonic() - since > PATIENCE:
                raise AssertionError("nepenthes hangs:\n" + self.output.read_text()[-3000:])

    def script(self, name):
        """Runs healthcheck.py or auto_update.py once, as cron does, and returns its exit code."""
        self.world.note("cron", name)
        result = subprocess.run(self.python(self.root / name), cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=PATIENCE)
        with open(self.output, "a") as out:
            out.write(result.stdout + result.stderr)
        for name in ("watch_ok.json", "security_outbox.jsonl.failed"):  # files are dated by the made-up clock too
            if self.data(name).exists():
                os.utime(self.data(name), (self.world.now, self.world.now))
        return result.returncode

    def cron(self):
        assert self.script("healthcheck.py") == 0, self.output.read_text()[-3000:]

    def close(self):
        self.kill()
        self.aws.down()
        for server in (self.mac, self.key_watch, self.switchbot):
            server.https.close()
        self.world.close()

    def timeline(self):
        return "".join(f"{self.world.local(t):%d %H:%M:%S}  {what:15} {detail}\n" for t, what, detail in self.world.history)


def eventually(check, seconds=15):
    """For what a thread of the program does on its own time. Returns the first true result."""
    end = time.monotonic() + seconds
    while True:
        found = check()
        if found or time.monotonic() > end:
            return found
        time.sleep(0.02)
