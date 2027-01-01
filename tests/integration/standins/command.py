"""Stands in for the programs healthcheck and auto_update start: sudo, tmux, uv, journalctl, ..."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from worldclient import World  # noqa: E402

answer = World().ask("command", name=sys.argv[1], args=sys.argv[2:])
sys.stdout.write(answer["out"])
sys.exit(answer["code"])
