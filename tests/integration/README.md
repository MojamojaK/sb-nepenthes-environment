# Integration tests

The real programs, unchanged, as their own processes in a made-up world. A test lets the made-up time go on, breaks something,
and looks at what came out: plugs switched, files written, messages received by AWS, the Mac server and key-watch.

| File | What |
| --- | --- |
| `world.py` | Meters, plugs, air and clock. Ten made-up minutes take a few seconds. |
| `cloud.py` | AWS IoT (MQTT over TLS), the Mac server, key-watch and SwitchBot's device list, on this machine. |
| `harness.py` | A copy of the project in a temporary folder; starts, kills and restarts the programs; plays cron. |
| `standins/` | What the programs find instead of the clock, `bluepy-helper`, `gatttool`, `sudo`, `tmux` and the like. |
| `vendor/bluepy/` | bluepy's own Python file, so the tests also run on a Mac. |
| `last-run/` | A timeline and the logs of every test of the last run. Not in git. |

## Nothing real is reached

- The programs get an environment and an `.env` of their own, with localhost addresses and made-up keys.
- On a Mac, `sandbox-exec` forbids them and all their children the network, `sudo`, and writing to the home folder.
- In the CI, the whole test run has no network but localhost.
- `test_isolation.py` tries to get out and has to fail.

## Where the stand-ins differ from the real thing

- **Adverts** follow SwitchBot's published format. They are not recordings: the Pi's logs don't keep raw adverts.
- **gatttool's** texts come from BlueZ 5.82's source and the program on the Pi, not from a recorded session.
- **The air** is a simple model. It shows that the control reacts, not how warm the real enclosure gets.
- **Scans** mostly take 5 to 100 made-up seconds, so a day fits into minutes.
- **The Mac server** checks far less than the real one. Its own tests cover that side.
- **On a Mac** the connection to AWS shows no client certificate, because the AWS library would put it into the login Keychain.
  In the CI it has to show one.
- **Not covered:** radio range, the Bluetooth chip, the Pi's speed and memory, systemd, a real reboot, `uv sync`.
