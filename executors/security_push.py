"""Publishes security notices to AWS IoT, on the topic the Pi's certificate may already use."""
import json

from awscrt import mqtt

from config.env import MQTT_ALERT_CLIENT_ID, MQTT_TOPIC
from executors.log_push import get_connection_and_connect

TIMEOUT = 20


def publish(payloads):
    """Raises unless AWS confirmed every message."""
    if not payloads:
        return
    # Its own client ID: AWS drops the older of two connections with the same one (nepenthes' log push).
    connection = get_connection_and_connect(MQTT_ALERT_CLIENT_ID, timeout=TIMEOUT)
    try:
        for payload in payloads:
            sent, _ = connection.publish(topic=MQTT_TOPIC, payload=json.dumps(payload), qos=mqtt.QoS.AT_LEAST_ONCE)
            sent.result(TIMEOUT)
    finally:
        connection.disconnect().result(TIMEOUT)
