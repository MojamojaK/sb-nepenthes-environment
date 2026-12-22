import json
import logging
import threading
import pathlib
import datetime
import os
import time

from config.paths import DATA_DIR
from helpers.state_file import write_json
from config.device_aliases import watch_only_aliases
from config.env import MQTT_ENDPOINT, MQTT_PORT, MQTT_CLIENT_ID, MQTT_TOPIC, \
    MQTT_CERT_PATH, MQTT_KEY_PATH, MQTT_CA_PATH, MQTT_HEARTBEAT_ONLY

logger = logging.getLogger(__name__)

from awscrt import mqtt
from awsiot import mqtt_connection_builder
received_all_event = threading.Event()

TIMEOUT = 20        # seconds for each step; the control loop waits meanwhile
RETRY_AFTER = 60    # seconds after a failure, so that a dead network doesn't slow every cycle down

_failed_at = None

# Callback when the connection successfully connects
def on_connection_success(connection, callback_data):
    assert isinstance(callback_data, mqtt.OnConnectionSuccessData)
    logger.info("Connection Successful with return code: {} session present: {}".format(callback_data.return_code, callback_data.session_present))

# Callback when a connection attempt fails
def on_connection_failure(connection, callback_data):
    assert isinstance(callback_data, mqtt.OnConnectionFailureData)
    logger.error("Connection failed with error code: {}".format(callback_data.error))

# Callback when a connection has been disconnected or shutdown successfully
def on_connection_closed(connection, callback_data):
    logger.info("Connection closed")

def on_connection_interrupted_do_nothing(connection, error, **kwargs):
    pass

def on_connection_resumed(connection, return_code, session_present, **kwargs):
    pass

def on_message_received(topic, payload, dup, qos, retain, **kwargs):
    received_all_event.set()

def get_connection_and_connect(client_id=MQTT_CLIENT_ID, timeout=TIMEOUT):
    mqtt_connection = mqtt_connection_builder.mtls_from_path(
        endpoint=MQTT_ENDPOINT,
        port=MQTT_PORT,
        cert_filepath=MQTT_CERT_PATH,
        pri_key_filepath=MQTT_KEY_PATH,
        ca_filepath=MQTT_CA_PATH,
        client_id=client_id,
        clean_session=False,
        keep_alive_secs=30,
        on_connection_resumed=on_connection_resumed,
        on_connection_interrupted=on_connection_interrupted_do_nothing,
        on_connection_success=on_connection_success,
        on_connection_failure=on_connection_failure,
        on_connection_closed=on_connection_closed)
    logger.debug("Connecting to %s with client ID '%s'...", MQTT_ENDPOINT, client_id)
    connect_future = mqtt_connection.connect()
    connect_future.result(timeout)
    logger.debug("Connected!")
    return mqtt_connection

def subscribe(mqtt_connection: mqtt.Connection):
    subscribe_future, _ = mqtt_connection.subscribe(
        topic=MQTT_TOPIC,
        qos=mqtt.QoS.AT_MOST_ONCE,
        callback=on_message_received)
    subscribe_future.result(TIMEOUT)
    logger.debug("Subscribed!")

def default(o):
    if hasattr(o, "isoformat"):
        return o.astimezone().isoformat()
    else:
        return str(o)

def publish(mqtt_connection: mqtt.Connection, data):
    received_all_event.clear()
    message = json.dumps(data, sort_keys=True, default=default)
    publish_future, _ = mqtt_connection.publish(
        topic=MQTT_TOPIC,
        payload=message,
        qos=mqtt.QoS.AT_MOST_ONCE)
    publish_future.result(TIMEOUT)
    logger.debug("Published!")
    # Without its own message back nobody knows whether AWS took it (it is sent without a receipt)
    if not received_all_event.wait(timeout=TIMEOUT):
        raise TimeoutError("AWS did not send the message back")
    logger.debug("Callbacked!")

def disconnect(mqtt_connection: mqtt.Connection):
    disconnect_future = mqtt_connection.disconnect()
    disconnect_future.result(TIMEOUT)
    logger.debug("Disconnected")

def _get_last_log_push():
    try:
        lp_path = os.path.join(DATA_DIR, "log_push.json")
        with open(lp_path, "r") as f:
            lp = json.load(f)
        return datetime.datetime.fromisoformat(lp["timestamp"]) if "timestamp" in lp else datetime.datetime.min
    except (FileNotFoundError, json.JSONDecodeError, KeyError, ValueError, TypeError):
        return datetime.datetime.min

def _set_last_log_push():
    write_json(os.path.join(DATA_DIR, "log_push.json"), {"timestamp": datetime.datetime.now().isoformat()})

def extract_diff(data, last_data):
    return {
        **{key: { version: {alias:  device for alias, device in dd.items() if alias not in watch_only_aliases and last_data.get(key, {}).get(version, {}).get("Datetime", datetime.datetime.min) != device.get("Datetime", datetime.datetime.min)} for version, dd in data[key].items()} for key in ["meters", "plugs"]},
        **{key: v for key, v in data.items() if key not in ["meters", "plugs"]}
    }

_last_data = {}

def task(data):
    global _last_data, _failed_at
    # A last push "in the future" is from before the clock was set back
    if datetime.timedelta() <= datetime.datetime.now() - _get_last_log_push() < datetime.timedelta(minutes=2):
        logger.debug("Log push skipped (cooldown)")
        return { }
    if _failed_at is not None and time.monotonic() - _failed_at < RETRY_AFTER:
        return { "log_push_successful": False }
    if MQTT_HEARTBEAT_ONLY:
        filtered_data = {key: bool(data.get(key, False)) for key in ("should_heartbeat", "loop_alive")}
    else:
        filtered_data = extract_diff(data, _last_data)
    logger.debug("Log push filtered data: %s", filtered_data)
    try:
        mqtt_connection = get_connection_and_connect()
        subscribe(mqtt_connection)
        publish(mqtt_connection, filtered_data)
        disconnect(mqtt_connection)
    except Exception as e:
        logger.error("Log push failed: %s %s", type(e).__name__, e)
        _failed_at = time.monotonic()
        return { "log_push_successful": False }
    _failed_at = None
    _set_last_log_push()
    _last_data = data
    logger.info("Log push successful")
    return { "log_push_successful": True }

