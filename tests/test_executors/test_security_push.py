import json
from unittest.mock import MagicMock, patch

import pytest

from config.env import MQTT_ALERT_CLIENT_ID, MQTT_CLIENT_ID
from executors import log_push, security_push


@pytest.fixture
def connection():
    c = MagicMock()
    c.publish.return_value = (MagicMock(), 1)
    with patch.object(security_push, "get_connection_and_connect", return_value=c) as connect:
        c.connect_call = connect
        yield c


def test_sends_every_payload_and_disconnects(connection):
    security_push.publish([{"security_alert": [1]}, {"security_log": [2]}])
    connection.connect_call.assert_called_once_with(MQTT_ALERT_CLIENT_ID, timeout=security_push.TIMEOUT)
    assert [json.loads(c.kwargs["payload"]) for c in connection.publish.call_args_list] == [
        {"security_alert": [1]}, {"security_log": [2]}]
    connection.disconnect.assert_called_once()


def test_nothing_to_send_does_not_connect(connection):
    security_push.publish([])
    connection.connect_call.assert_not_called()


def test_unconfirmed_message_raises_and_still_disconnects(connection):
    connection.publish.return_value[0].result.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        security_push.publish([{}])
    connection.disconnect.assert_called_once()


def test_client_ids_differ():
    assert MQTT_ALERT_CLIENT_ID != MQTT_CLIENT_ID


def test_connection_uses_the_given_client_id_and_timeout():
    with patch.object(log_push.mqtt_connection_builder, "mtls_from_path") as build:
        log_push.get_connection_and_connect("other", timeout=5)
    assert build.call_args.kwargs["client_id"] == "other"
    build.return_value.connect.return_value.result.assert_called_once_with(5)
