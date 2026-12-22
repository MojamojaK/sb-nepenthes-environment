"""N. Fan is only watched: it must not affect the heartbeat, AWS or the start-up refresh."""
import datetime
from unittest.mock import patch

from config.device_config_store import should_refresh
from evaluators.heartbeat import task as heartbeat
from executors import log_push


def test_heartbeat_ignores_it():
    assert heartbeat({"meters": {"v0": {"N. Meter 1": {"Valid": True}}},
                      "plugs": {"v0": {"N. Pump": {"Valid": True}, "N. Fan": {"Valid": False}}}})["should_heartbeat"] is True


def test_no_refresh_when_never_seen():
    assert should_refresh({"plugs": {"v0": {"N. Fan": {"MacAddress": "AA:BB:CC:DD:EE:FF"}}}}) is False


def test_not_sent_to_aws():
    now = datetime.datetime.now()
    diff = log_push.extract_diff({"meters": {"v0": {}}, "plugs": {"v0": {"N. Fan": {"Datetime": now}, "N. Pump": {"Datetime": now}}}}, {})
    assert list(diff["plugs"]["v0"]) == ["N. Pump"]


@patch("executors.log_push._set_last_log_push")
@patch("executors.log_push.disconnect")
@patch("executors.log_push.publish")
@patch("executors.log_push.subscribe")
@patch("executors.log_push.get_connection_and_connect")
@patch("executors.log_push._get_last_log_push", return_value=datetime.datetime.min)
def test_heartbeat_only(_last, _connect, _subscribe, publish, _disconnect, _set):
    with patch("executors.log_push.MQTT_HEARTBEAT_ONLY", True):
        log_push.task({"meters": {"v0": {}}, "plugs": {"v0": {}}, "should_heartbeat": True, "cooler_frozen": False})
    assert publish.call_args[0][1] == {"should_heartbeat": True, "loop_alive": False}
