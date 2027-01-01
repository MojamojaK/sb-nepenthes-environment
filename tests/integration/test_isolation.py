"""Proof that these tests reach nothing real, and that the stand-ins are what they say."""
import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.harness import PROJECT, STANDINS

ATTEMPT = """
import socket, sys
for what in (lambda: socket.create_connection(("192.0.2.1", 443), 2), lambda: socket.create_connection(("example.com", 443), 2),
             lambda: socket.getaddrinfo("example.com", 443)):
    try:
        what()
    except PermissionError as e:
        print("blocked:", e)
    else:
        sys.exit("got out")
"""


def run(pi, *command):
    return subprocess.run(command, cwd=pi.root, env=pi.env, capture_output=True, text=True, timeout=60)


def test_the_program_has_no_way_out(pi):
    (pi.root / "attempt.py").write_text(ATTEMPT)
    result = run(pi, *pi.python("attempt.py"))
    assert result.returncode == 0 and result.stdout.count("blocked:") == 3, result.stdout + result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="sandbox-exec is a Mac program")
def test_the_mac_blocks_whole_processes(pi):
    """Also what Python can't see: the AWS library's own connections, and every program started."""
    code = "import socket; s = socket.socket(); s.settimeout(3); s.connect(('{}', {}))"
    out = run(pi, *pi.command_line(sys.executable, "-c", code.format("192.0.2.1", 443)))
    assert "PermissionError" in out.stderr
    local = run(pi, *pi.command_line(sys.executable, "-c", code.format("127.0.0.1", pi.world.port)))
    assert local.returncode == 0, local.stderr
    assert run(pi, *pi.command_line("/usr/bin/sudo", "-n", "true")).returncode != 0
    marker = Path.home() / ".nepenthes-test-must-not-exist"
    assert run(pi, *pi.command_line("/usr/bin/touch", str(marker))).returncode != 0 and not marker.exists()


@pytest.mark.skipif(not (os.environ.get("CI") and sys.platform == "linux"), reason="the CI runs without a network")
def test_the_ci_has_no_network():
    code = "import socket; s = socket.socket(); s.settimeout(3); s.connect(('192.0.2.1', 443))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert "Network is unreachable" in out.stderr


def test_only_stand_ins_are_found(pi):
    for name in ("sudo", "tmux", "uv", "gatttool", "hciconfig", "journalctl", "bluepy-helper"):
        found = run(pi, "/bin/sh", "-c", f"command -v {name}").stdout.strip()
        assert found == str(pi.bin / name)


def test_nothing_real_is_in_the_copy(pi):
    values = dict(line.split("=", 1) for line in (pi.root / ".env").read_text().splitlines())
    assert values["MQTT_ENDPOINT"] == "localhost" and values["MAC_INGEST_URL"].startswith("https://localhost:")
    assert values["KEY_WATCH_URL"].startswith("https://localhost:")
    assert sorted(p.name for p in (pi.root / "data").iterdir()) == ["device_config.json"]
    assert not {"AWS_PROFILE", "AWS_ACCESS_KEY_ID", "SB_TOKEN"} & set(pi.env) and pi.env["HOME"] != os.environ["HOME"]


def test_the_live_program_knows_nothing_of_these_tests():
    for path in PROJECT.rglob("*.py"):
        name = path.relative_to(PROJECT)
        if name.parts[0] not in ("tests", ".venv"):
            assert "WORLD_" not in path.read_text() and "tests." not in path.read_text(), name


def test_bluepy_is_the_one_the_pi_runs():
    ours = (STANDINS.parent / "vendor/bluepy/btle.py").read_bytes()
    assert hashlib.sha256(ours).hexdigest() == "2cb84505a35ac287df64bfee599ce65061ba4f7414b5ad8c31a0e903f52e8521"
    installed = next(iter(Path(sys.prefix).rglob("site-packages/bluepy/btle.py")), None)
    if installed:  # on Linux
        assert installed.read_bytes() == ours
    else:
        assert importlib.util.find_spec("_scproxy") or sys.platform == "darwin"
