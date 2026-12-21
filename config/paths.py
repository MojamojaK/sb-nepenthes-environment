import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(PROJECT_ROOT, "data")
os.makedirs(DATA_DIR, exist_ok=True)

# bluepy's Bluetooth program, owned by root (pi-setup/harden-pi.sh). The copy in .venv belongs to the user, so
# whatever replaced it would be given the network rights.
ROOT_BLUEPY_HELPER = "/usr/local/lib/nepenthes/bluepy-helper"
