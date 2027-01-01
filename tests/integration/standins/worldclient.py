"""How the stand-in programs ask the test what to do: one JSON line there, one back."""
import json
import os
import socket


class World:
    def __init__(self):
        self._socket = socket.create_connection(("127.0.0.1", int(os.environ["WORLD_PORT"])))
        self._file = self._socket.makefile("rw")

    def ask(self, op, **args):
        self._file.write(json.dumps({"op": op, **args}) + "\n")
        self._file.flush()
        line = self._file.readline()
        if not line:
            raise SystemExit(1)  # the test is over
        return json.loads(line)
