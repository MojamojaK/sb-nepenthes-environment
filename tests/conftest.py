import os

import pytest

# Provide dummy values for required environment variables so that
# ``config.env`` can be imported during test collection even when no
# ``.env`` file is present (e.g. in CI).
_REQUIRED_ENV = {
    "MQTT_ENDPOINT": "test-endpoint",
    "MQTT_CLIENT_ID": "test-client-id",
    "MQTT_TOPIC": "test/topic",
    "MQTT_CERT_PATH": "/tmp/cert.pem",
    "MQTT_KEY_PATH": "/tmp/key.pem",
    "MQTT_CA_PATH": "/tmp/ca.pem",
    "SB_TOKEN": "test-token",
    "SB_SECRET_KEY": "test-secret",
    "NEPENTHES_SCRIPT_PATH": "/tmp/nepenthes.py",
}

for key, value in _REQUIRED_ENV.items():
    os.environ.setdefault(key, value)


@pytest.fixture(autouse=True)
def security_outbox(monkeypatch, tmp_path):
    """No test writes security notices into the real data/ folder."""
    from helpers import security_alerts
    path = tmp_path / "security_outbox.jsonl"
    monkeypatch.setattr(security_alerts, "OUTBOX_PATH", str(path))
    return path


@pytest.fixture(autouse=True)
def plug_refusals_state(monkeypatch, tmp_path):
    """Every test starts without refusing plugs, and none writes into the real data/ folder."""
    from helpers import plug_refusals
    path = tmp_path / "plug_refusals.json"
    monkeypatch.setattr(plug_refusals, "STATE_PATH", str(path))
    monkeypatch.setattr(plug_refusals, "_refusals", None)
    return path


@pytest.fixture(autouse=True)
def fresh_control_state(monkeypatch, tmp_path):
    """What the evaluators and executors remember between cycles starts empty, and freeze state stays out of data/."""
    from evaluators import cooler_heater, fogger, heartbeat
    from executors import desired_states, log_push
    from helpers import cooler_frozen
    monkeypatch.setattr(cooler_heater, "_rotated", False)
    monkeypatch.setattr(fogger, "_no_power_since", None)
    monkeypatch.setattr(fogger, "_off_until", None)
    monkeypatch.setattr(heartbeat, "_started", None)
    monkeypatch.setattr(desired_states, "_ignoring", {})
    monkeypatch.setattr(log_push, "_failed_at", None)
    monkeypatch.setattr(cooler_frozen, "_last_look", None)
    monkeypatch.setattr(cooler_frozen, "_last_meters", None)
