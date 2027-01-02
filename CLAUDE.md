# CLAUDE.md

## Project overview

BLE-based environment controller for Nepenthes (tropical pitcher plants) running on a Raspberry Pi Zero W. Reads SwitchBot Meter/Plug Mini devices via Bluetooth, evaluates conditions, and toggles plugs.

## Commands

### Install dependencies
```
uv sync
```

### Run tests
```
uv run pytest
```

### Run tests with HTML coverage report
```
uv run pytest --cov-report=html
```

### Integration tests

`tests/integration/` starts the real `nepenthes.py`, `healthcheck.py` and `auto_update.py` as processes in a made-up world
(`world.py`: meters, plugs, air and clock; `cloud.py`: AWS, Mac server, key-watch, SwitchBot). They run with `uv run pytest`;
alone: `uv run pytest --no-cov tests/integration`. What happened in each test is in `tests/integration/last-run/<test>/timeline.txt`
(not in git). They never reach a real device or service, and refuse to run on the Pi. What differs from the real thing is
listed in `tests/integration/README.md`.

## Architecture

- `evaluators/` — Pure-logic modules that inspect device data and annotate it (e.g. validity checks, overload detection, heartbeat decisions). Each evaluator exposes a `task(data)` function.
- `executors/` — Side-effect modules that act on evaluated data (BLE toggle, MQTT publish, heartbeat file write). Each exposes a `task(data)` function.
- `config/` — Static configuration (device aliases, desired states, thresholds).
- `drivers/` — Low-level BLE and SwitchBot API drivers.
- `config/settings.py` — What the web app can change (schedules, thresholds, overrides, forced thaw, maintenance). Checks every document from the Mac; without a good one the values in `config/desired_states.py` apply. The same rules are in nepenthes-server's `src/settings.mjs`: change both. A new kind of setting is announced in `SETTINGS_SUPPORT` (`drivers/mac_client.py`), so the server never sends it to a Pi that would refuse it.
- `executors/mac_push.py`, `drivers/mac_client.py` — Once a minute, sends readings and events to nepenthes-server and fetches settings, from its own thread. The control loop must never wait for it. Unsent readings wait in `data/mac_queue.jsonl` (24 hours).
- `helpers/` — Small utilities (deep_update, etc.).
- `nepenthes.py` — Main entry point; runs the evaluate → execute pipeline.
- `tests/` — pytest test suite. Uses `uv run pytest` (not bare `pytest` or `python -m pytest`).

## Raspberry Pi maintenance

See README.md for initial setup.

Before changing anything, `git fetch` and compare with what the Pi runs (`ssh pi0 'cd ~/bin/nepenthes && git log --oneline -1'`). The Pi tracks `origin/main`, and a local clone can be far behind it.

### The Pi

This repo is public. Private values are placeholders in `<ANGLE_BRACKETS>`; the real ones are on the owner's Mac in `~/.config/sb-nepenthes-environment/pi-details.md`. Never write them into this repo, a commit message or a PR.

- SSH alias: `pi0` (set up in the Mac's `~/.ssh/config`). Use `ssh -o BatchMode=yes pi0 ...` so a broken key fails fast instead of hanging on a password prompt.
- Raspberry Pi Zero W (Rev 1.1, not Zero 2 W): armv6l, 429 MB RAM. Raspberry Pi OS 32-bit, Debian 13 (trixie), system Python 3.13. Everything is slow. The desktop packages are installed but don't start (`multi-user.target` since 2026-12-22), and nobody is logged in on the screen automatically.
- Installed fresh on 2026-10-27 (see "Fresh install"). The previous SD card (Raspbian 11 bullseye, Python 3.9) can no longer run `main`, which requires Python 3.11+.
- Passwordless sudo covers only what healthcheck/auto_update run from cron; `pi-setup/limit-sudo.sh` holds the list. Anything else, apt included, asks for the user's password every time, so the user runs it from an interactive `ssh -t pi0`. If you add a new `sudo` call to the code, add it to `limit-sudo.sh` and re-run it on the Pi first, or cron will fail on it. The rollback is in the private note.
- The project lives at `~/bin/nepenthes`, cloned over HTTPS (the repo is public, so the Pi has no GitHub key). nepenthes runs in tmux session `nep-session` (`uv run nepenthes.py`); it is not a systemd service.
- Cron (`crontab -l`): `healthcheck.py` every minute, `auto_update.py` every 30 minutes.
- Network: NetworkManager, static address set via cloud-init `network-config` on the boot partition.

### Things that reboot the Pi

Anything long-running on the Pi (apt upgrades, compiling wheels) can be killed mid-way by these:

- **healthcheck.py** reboots when the heartbeat is stale (with backoff 3/5/10/30/60 min, see `data/reboot_history.json`), but not in the first 5 minutes of a nepenthes process. While the backoff holds a reboot up, it resets Bluetooth once. It also runs `uv sync` + `setcap` when it (re)starts nepenthes.
- **auto_update.py** pulls `origin/main` and reboots when there are new commits. So pushing to `main` deploys to the Pi and reboots it within 30 minutes. It announces the new commits first, then loads the new version in a temporary folder and refuses one that doesn't load (`deploy.refused`, once per commit). It tries a refused commit again every 30 minutes, and sends a second `deploy` notice before installing one that passes later; when only git fails, one notice says that it will be installed without another. The next commit can repair it. While the installed version itself doesn't load, no notice can be sent and a repair is installed without one. It uses only the standard library until then, so a broken version on the Pi can still be repaired from `main`. A version that loads but misbehaves is not rolled back.

**Before any maintenance, enable maintenance mode on the Pi's working copy only** (do not commit it):

```
ssh pi0 'cd ~/bin/nepenthes && sed -i "s/^MAINTANECE_MODE = False$/MAINTANECE_MODE = True/" healthcheck.py'
# ...maintenance...
ssh pi0 'cd ~/bin/nepenthes && git checkout healthcheck.py'
```

With `MAC_SETTINGS=1`, the web app's メンテナンス does the same until the time you set (at most 24 hours), and also pauses `auto_update.py`. The flag above keeps working when the Mac can't be reached.

Restore it before pushing a change of `healthcheck.py` to `main`: `auto_update` doesn't overwrite a file edited on the Pi and says so once (`deploy.refused`).

### OS patching

apt needs the user's password, so put a script on the Pi and let the user start it: `ssh -t pi0 sudo bash os-update.sh`. Run apt through `systemd-run` so a dropped SSH session (e.g. openssh-server restarting) cannot kill it, and keep existing config files. `--with-new-pkgs` matters: a plain `upgrade` holds back every new kernel.

```
systemd-run --unit=nep-os-update sh -c 'export DEBIAN_FRONTEND=noninteractive
  (apt-get update && apt-get -y --with-new-pkgs -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold upgrade
   echo EXIT=$?) >/var/log/nep-os-update.log 2>&1'
```

Poll for `^EXIT=` in the log. ~190 packages took under an hour (2026-12-22).

If dpkg was interrupted (e.g. by a reboot):

```
sudo dpkg --configure -a --force-confold
sudo apt-get -y --fix-broken install    # needed when half-unpacked packages have mismatched deps
sudo apt-get -y upgrade
```

Verify: `apt list --upgradable` is empty, `sudo apt-get check` is clean, and check `/var/run/reboot-required` (only a kernel/firmware update needs a reboot).

### Python dependencies

- PyPI has no armv6l wheels for `awscrt` or `bluepy`, so `pyproject.toml` takes both from **piwheels on armv6l only** (`[tool.uv.sources]`). `awscrt` is a direct dependency only so that override applies. Without it the Pi compiles awscrt from source (75+ minutes).
- `awsiotsdk` pins an exact `awscrt` version (e.g. 1.31.0 -> `awscrt==0.36.1`). Before upgrading, check piwheels has a wheel for the new version and the Pi's Python: `https://www.piwheels.org/project/awscrt/`.
- piwheels' armv6l wheels are tagged `linux_armv7l` inside (built on ARMv7, runs fine on the Zero). uv sees the installed packages as mismatched and reinstalls them on every `uv run`, so cron sets `UV_NO_SYNC=1`. healthcheck still runs `uv sync` before it starts nepenthes. `uv sync --dry-run` on the Pi always shows `~ awscrt` / `~ bluepy`; that is expected.
- `bluepy-helper` is hard-linked from the uv cache, so `setcap` survives these reinstalls.

To upgrade:

1. Locally: `uv lock --upgrade && uv sync && uv run pytest`. Check `uv.lock` lists a piwheels `linux_armv6l` wheel for the Pi's Python (cp313) for `awscrt` and `bluepy`.
2. Optionally test on the Pi in a scratch dir (live `.venv` untouched): `scp pyproject.toml uv.lock pi0:nep-test/` then `ssh pi0 'cd nep-test && ~/.local/bin/uv sync --frozen --no-dev --no-install-project'`. It should take seconds and build nothing.
3. Commit and push `uv.lock` (ask the user first). `auto_update` announces, installs and reboots. On restart, healthcheck runs `uv sync` and re-applies `setcap` to `bluepy-helper`.

### Heartbeat / reboot loops

`evaluators/heartbeat.py` gives three answers, because they lead to different things:

- `in_control`: the loop runs and at least one plug is heard over Bluetooth. Written to `data/heartbeat.json`; without it healthcheck reboots the Pi (with backoff, at the end every ~60 minutes).
- `loop_alive`: the same, after 5 steady minutes. AWS switches the coolers, heater and UV lamp off after 45 minutes without it. A loop that keeps crashing counts as gone.
- `should_heartbeat`: also **every plug** and **at least one meter** is heard. AWS pages the owner after 45 minutes without it. One flaky plug pages, but no longer reboots the Pi.

An invalid meter is tolerated: cooling then follows only the valid meters and their targets, heating still needs every target to be missed (the invalid meter borrows the warmest reading), and humidity uses the valid ones. **Without any meter nothing cools or heats**, except by the clock (UV lamp hours, fan windows) or, for the coolers, by an override. Nothing heats from 30 °C up, whatever the settings say (`MAX_HEATING_TEMPERATURE`). `executors/device_notice.py` sends one notice for each: `meter.dead` / `plug.unseen` after 30 minutes, `meter.all_dead` after 5, and `meter.back` / `plug.seen`.

To find the culprit, look at the last JSON block in `data/nepenthes_state.log` for a device with `"Valid": false` and no `Datetime`/`BatteryVoltage`. Usually it is a flat battery or a device out of BLE range.

After a start the loop waits up to 2 minutes for a meter and for the clock (the Pi has none of its own) before it switches anything.

A plug that is seen but **refuses its connection, goes silent, or says yes and doesn't switch** (`helpers/plug_refusals.py`) stops the heartbeat only while a stuck Bluetooth adapter could be the cause: at most one reboot for a single plug, none once another plug has been switched since. Otherwise the loop goes on, tries that plug at most every 5 minutes, and sends the notice `plug.refused` with its name (after 2 minutes, then every 6 hours). Usual causes: the SwitchBot app on a phone holds the connection, or the plug hangs (unplug it for 10 seconds). On 2026-12-22 one such plug rebooted the Pi twice.

### Fresh install

How the Pi was set up on 2026-10-27. Downtime was ~30 minutes, and nothing had to be typed on the Pi.

1. **Flash** a new SD card with Raspberry Pi Imager: device "Raspberry Pi Zero", OS "Raspberry Pi OS Lite (32-bit)" (64-bit will not boot on armv6). Customisation: hostname `<PI_HOSTNAME>`, user `<PI_USER>` with a password (firstboot needs it to limit passwordless sudo; keep it in the password manager), Wi-Fi with country JP, timezone `Asia/Tokyo`, SSH public-key only with the Mac's `<SSH_KEY>.pub`.
2. **Static IP:** with the card mounted on the Mac (`/Volumes/bootfs`), edit `network-config` so `wlan0` has `dhcp4: false`, `addresses: [<PI_ADDRESS>/24]`, `routes: [{to: default, via: <ROUTER_ADDRESS>}]`, `nameservers: {addresses: [<ROUTER_ADDRESS>, 1.1.1.1]}`. Never print this file: it holds the Wi-Fi password.
3. **Stage the setup** on the boot partition, copying secrets straight from the running Pi (no copy left on the Mac):
   ```
   D=/Volumes/bootfs/nepenthes-setup; mkdir -p $D/data
   cp pi-setup/firstboot.sh $D/setup.sh
   scp pi0:bin/nepenthes/.env pi0:.config/N_home.cert.pem pi0:.config/N_home.private.key pi0:.config/root-CA.crt $D/
   scp pi0:bin/nepenthes/data/{device_config,cooler_balance_state,cooler_frozen_state}.json $D/data/
   ```
   Then append `  - [ bash, /boot/firmware/nepenthes-setup/setup.sh ]` to `runcmd:` in `user-data`, and eject.
4. **Cut over:** `ssh pi0 sudo shutdown -h now`, swap cards, power on, and `ssh-keygen -R <PI_ADDRESS>`. SSH comes up ~10 minutes after power-on. The setup takes ~5 more and logs to `/var/log/nepenthes-setup.log` (ends with `NEPENTHES SETUP DONE`). It deletes `nepenthes-setup/` from the boot partition when done; if it fails, it moves it to `/root/nepenthes-setup` (`setup.sh` says at the top how to try again).
5. **Verify:** `data/heartbeat.json` updates, every device in `data/nepenthes_state.log` is `Valid`, `data/log_push.json` updates (MQTT). Then do a reboot test.

`pi-setup/firstboot.sh` handles two traps from the 2026-10-27 install:
- **Bluetooth is RF-kill soft-blocked on a fresh image.** `hciconfig hci0` shows `DOWN`, every scan fails with `scanend ... Rejected`, no device is ever valid, and healthcheck reboot-loops. Fix: `sudo rfkill unblock bluetooth` (persists across reboots).
- **`UV_NO_SYNC=1` in cron** (see "Python dependencies").

The script also makes the journal persistent (`/etc/systemd/journald.conf.d/50-persistent.conf`: at most 100 MB, at least 2 GB kept free, entries older than a month deleted, synced every minute). Raspberry Pi OS keeps it in RAM by default, which hides the cause of unexpected reboots.

Rollback: keep the old card until the new install has proven itself. It only works while `requires-python` still allows the old card's Python.

### Unexpected reboots

healthcheck logs `Rebooting...` and auto_update logs `Rebooting after update...` before they reboot. If neither did, check:

- `journalctl -b -1 -n 50`: the last messages before the reset. A log that just stops means a power cut or a hang (systemd runs the 1-minute hardware watchdog).
- `vcgencmd get_throttled`: anything other than `0x0` means under-voltage or throttling since boot.
- The cloud side (`nepenthes_cdk`, AWS us-west-2) turns the Pi's SwitchBot plug **on** after 15 minutes without a heartbeat. It never turns it off, so it can't restart a hung Pi; that is the hardware watchdog's job (1 minute). Cutting the power from the cloud was left out on purpose: a missing heartbeat often means a device out of range, not a hang, and if the "on" after the "off" failed the Pi would stay dark. Check the logs of the `NPiPlugOnLambda` function and `aws cloudwatch describe-alarm-history`.

The Pi has no hardware clock. After an unclean reboot it starts from the last saved time and jumps at the NTP sync, so log timestamps from the two boots can overlap.

### Security

- **key-watch beat:** `executors/key_watch.py` reports `nepenthes-pi` to key-watch on Cloudflare at most every 5 minutes, after a finished cycle (`KEY_WATCH_URL`, `KEY_WATCH_TOKEN` in `.env`). It also needs a look at the journal by healthcheck in the last 15 minutes (`data/watch_ok.json`): otherwise somebody who stops cron would end the login alerts and the restarts without anyone noticing. It doesn't depend on the devices: a cycle with every device invalid still beats, and the AWS heartbeat alarm covers that. Normal gaps: up to 5 minutes, about 10 across a reboot.
- **Notices:** `helpers/journal_watch.py` (run by healthcheck every minute, also in maintenance mode) reads the journal for SSH logins, sudo use, password and `authorized_keys` changes, and a cleared journal. `auto_update.py` announces new commits and tests and installs exactly those, only once AWS confirmed the notice: none of the new code runs before that, so it can't hide its own arrival. If AWS IoT is broken, updates therefore stop; fix it, or update by hand (`git pull`, `sudo reboot`). `helpers/security_alerts.py` queues notices in `data/security_outbox.jsonl` and sends them over MQTT (`security_alert` = tell the owner, `security_log` = only store; nepenthes_cdk handles both) and to the Mac server as `security.*` events.
- **`pi-setup/harden-pi.sh`** (run by hand with sudo, after the code is on the Pi): root-owned copy of `bluepy-helper` in `/usr/local/lib/nepenthes`, so passwordless `setcap` goes away; rpcbind off; boot partition readable by root only. Run it again after a bluepy upgrade.
- **What counts as new:** a login alerts when its user, key and address haven't been seen together (`data/journal_watch.json`), so the first login after a DHCP change alerts too. sudo alerts unless it is exactly what cron runs.
- **SwitchBot key:** optional. It only fetches the device list, but can switch every device of the account, so it should not stay on the Pi. After adding or replacing a device, put `SB_TOKEN` and `SB_SECRET_KEY` back into `.env`, restart nepenthes, wait for `Device config refreshed`, and remove them again. An answer that lacks a known device is not used; after removing or renaming one, delete `data/device_config.json*` first. `device_config.json.copy` takes over when the list is damaged.
- **OS:** trixie (Debian 13) is supported. When a Debian release reaches end of life, do a fresh install (see "Fresh install") rather than an in-place release upgrade.
- **OS updates are manual** (see "OS patching"), about once a month: an unattended upgrade can load the Zero so much that the heartbeat goes stale, and healthcheck would then reboot it in the middle of dpkg.
- **Dev dependencies stay off the Pi:** crontab sets `UV_NO_DEV=1`, so `uv run`/`uv sync` skip the dev group (pytest etc.). Dependabot alerts with `scope: development` therefore don't affect the Pi.
- **Secrets:** `.env` and the AWS IoT key/cert in `~/.config/` should be mode 600.
- **SSH:** key-only; keep it that way.
- **`pi-setup/trim-services.sh`** (by hand with sudo): turns off avahi, cups, nfs-blkmap and the sound services. `--undo` brings them back.
- **If the Pi or its SD card is stolen:** the card isn't encrypted. Revoke, in this order: the IoT certificate (AWS IoT), the Cloudflare Access service token, the key-watch token (keyward), then change the Wi-Fi password. The first can send fake heartbeats and notices, the second can read and send data on the Mac server. Nothing on the card can switch a plug over the internet or push to GitHub.
- **Bluetooth:** SwitchBot plugs take commands from anyone in range, without a password. The notice `plug.refused` and the readings are what would show it.
- **Logs:** `data/nepenthes.log` keeps 7 days, `nepenthes_state.log` 2 days (about 150 MB).
- **IPv6:** off on `wlan0` (`/etc/sysctl.d/90-nepenthes-no-ipv6.conf`, written by `pi-setup/disable-ipv6.sh` since the 2026-12-19 security review). Without it the kernel takes a public address from the router, although NetworkManager ignores IPv6. Undo: `sudo bash ~/bin/nepenthes/pi-setup/disable-ipv6.sh --undo`.
- **GitHub:** the Pi has no GitHub credentials. It pulls the public repo over HTTPS.
- To audit: `uv export --frozen --all-groups --no-hashes --no-emit-project -o req.txt && uvx pip-audit -r req.txt --no-deps --disable-pip`. pip-audit evaluates environment markers for the *local* Python, so if the lock has version-specific pins (two versions of one package), audit the other one explicitly. For code, run `uvx bandit -r . -x ./.venv,./tests,./htmlcov`.
