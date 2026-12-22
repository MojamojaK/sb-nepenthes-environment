import os

from config.paths import PROJECT_ROOT


def _load_dotenv():
    env_path = os.path.join(PROJECT_ROOT, ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()

# AWS IoT MQTT
MQTT_ENDPOINT = os.environ["MQTT_ENDPOINT"]
MQTT_PORT = int(os.environ.get("MQTT_PORT", "8883"))
MQTT_CLIENT_ID = os.environ["MQTT_CLIENT_ID"]
MQTT_TOPIC = os.environ["MQTT_TOPIC"]
# For security notices: a second client ID that the certificate's policy allows
MQTT_ALERT_CLIENT_ID = os.environ.get("MQTT_ALERT_CLIENT_ID", "basicPubSub")
MQTT_CERT_PATH = os.environ["MQTT_CERT_PATH"]
MQTT_KEY_PATH = os.environ["MQTT_KEY_PATH"]
MQTT_CA_PATH = os.environ["MQTT_CA_PATH"]

# 1 = send AWS only the heartbeat (the readings go to the Mac)
MQTT_HEARTBEAT_ONLY = os.environ.get("MQTT_HEARTBEAT_ONLY") == "1"

# SwitchBot API. Optional: it only fills in the device list, and the key can switch every device of the
# account, so leave it out once data/device_config.json is there.
SB_TOKEN = os.environ.get("SB_TOKEN", "")
SB_SECRET_KEY = os.environ.get("SB_SECRET_KEY", "")

# Mac server (nepenthes-server). Optional: Mac push stays off unless MAC_INGEST_URL is set.
MAC_INGEST_URL = os.environ.get("MAC_INGEST_URL", "")
MAC_CF_ACCESS_CLIENT_ID = os.environ.get("MAC_CF_ACCESS_CLIENT_ID", "")
MAC_CF_ACCESS_CLIENT_SECRET = os.environ.get("MAC_CF_ACCESS_CLIENT_SECRET", "")
# 1 = also take the settings from there
MAC_SETTINGS = os.environ.get("MAC_SETTINGS") == "1"

# key-watch on Cloudflare: the loop reports in, so a dead or hung nepenthes is noticed. Optional.
# The URL ends in /beat. The token (keyward's beat-nepenthes-pi) only lets the Pi report in.
KEY_WATCH_URL = os.environ.get("KEY_WATCH_URL", "")
KEY_WATCH_TOKEN = os.environ.get("KEY_WATCH_TOKEN", "")

# System
NEPENTHES_SCRIPT_PATH = os.environ["NEPENTHES_SCRIPT_PATH"]
BT_INTERFACE = os.environ.get("BT_INTERFACE", "hci0")
