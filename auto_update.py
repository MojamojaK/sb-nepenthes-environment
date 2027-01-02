#!/usr/bin/env python3
"""Installs new commits of origin/main and reboots (cron, every 30 minutes).

It must be able to install the repair of a broken commit, so everything of our own is imported late, and a commit
that doesn't even load is not installed.
"""
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(SCRIPT_DIR, "data", "update_state.json")
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
GIT_TIMEOUT = 240

# Loads what cron runs. nepenthes.py is only compiled: it may need packages that are installed after the update.
LOADS = "import compileall, sys; sys.exit(not compileall.compile_dir('.', quiet=1)); "
IMPORTS = "import healthcheck, auto_update, sys; sys.exit(not auto_update.load())"


class _PlainLog:
    """When our own modules don't load. The journal watch reports these lines once it runs again."""

    @staticmethod
    def _write(text):
        print(text, file=sys.stderr)
        subprocess.run(["logger", "-t", "nepenthes-cron", f"auto_update: {text}"], check=False, timeout=30)

    info = error = _write


logger = _PlainLog()
healthcheck = events = security_alerts = None


def load():
    """Our own modules; False when they are broken."""
    global logger, healthcheck, events, security_alerts
    try:
        import healthcheck as _healthcheck
        from helpers import events as _events, security_alerts as _security_alerts
        from helpers.logger import setup_logger
        if isinstance(logger, _PlainLog):
            logger = setup_logger("auto_update", max_bytes=1_000_000, packages=("helpers", "executors"))
        healthcheck, events, security_alerts = _healthcheck, _events, _security_alerts
        return True
    except Exception as e:
        logger.error(f"The installed version is broken ({type(e).__name__}: {e}), looking for a repair")
        return False


def _in_maintenance():
    from config.env import MAC_SETTINGS
    from config.settings import maintenance_now
    return MAC_SETTINGS and maintenance_now()


# ── State: what the owner knows already, and a reboot that is still due ─────

def _read_state():
    try:
        with open(STATE_PATH) as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(state):
    try:
        with open(STATE_PATH + ".new", "w") as f:
            json.dump(state, f)
        os.replace(STATE_PATH + ".new", STATE_PATH)
    except OSError as e:
        logger.error(f"Can't save the update state: {e}")


def _boot_id():
    try:
        with open(BOOT_ID_PATH) as f:
            return f.read().strip()
    except OSError:
        return None


# ── Git ─────────────────────────────────────────────────────────────────────

def _git(args, text=True):
    try:
        return subprocess.run(["git"] + args, cwd=SCRIPT_DIR, capture_output=True, text=text, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 1, "" if text else b"", "took too long")


def _get_head(name):
    result = _git(["rev-parse", name])
    return result.stdout.strip() if result.returncode == 0 else None


def _fetch():
    result = _git(["fetch", "origin", "main"])
    if result.returncode != 0:
        logger.error("Failed to fetch: " + result.stderr.strip())
    return result.returncode == 0


def _changed(*args):
    return set(_git(["diff", "--name-only", *args]).stdout.splitlines())


def _why_not(local_head, remote_head):
    """Why this commit shouldn't be installed, or None. Runs nothing of the new version: it isn't announced yet."""
    if _git(["merge-base", "--is-ancestor", local_head, remote_head]).returncode != 0:
        return "main was rewritten, or this Pi has commits of its own"
    edited = _changed("HEAD") & _changed(local_head, remote_head)
    if edited:
        return "edited on the Pi: " + ", ".join(sorted(edited))
    return None


def _why_not_loading(remote_head):
    """Why the new version doesn't load, or None. This runs its code, so only after the owner was told."""
    archive = _git(["archive", remote_head], text=False)
    if archive.returncode != 0:
        return "can't read the new version"
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(folder, filter="data")
        os.symlink(os.path.join(SCRIPT_DIR, ".env"), os.path.join(folder, ".env"))  # the config needs its values
        for check in (LOADS, IMPORTS):
            try:
                result = subprocess.run([sys.executable, "-c", check], cwd=folder, capture_output=True, text=True,
                                        timeout=GIT_TIMEOUT)
            except subprocess.TimeoutExpired:
                return "the new version hangs while loading"
            if result.returncode != 0:
                return "the new version doesn't load: " + ((result.stderr or result.stdout).strip().splitlines() or ["?"])[-1]
    return None


# The owner's last news about a commit must be true when it is installed. Two entries in the state say what it was:
# "refused": it is not installed. "waiting": it will be, without another notice, as soon as git can.

def _without_refusal(state):
    return {k: v for k, v in state.items() if k not in ("refused", "waiting")}


def _announce(local_head, remote_head):
    """Tell the owner about new code before any of it runs, the loading test included: it could stop the message.

    Once per commit. False when the message didn't get out; the update then waits for the next run."""
    if _read_state().get("announced") == remote_head:
        return True
    log = _git(["log", "--format=%h %an: %s", f"{local_head}..{remote_head}"])
    commits = log.stdout.splitlines() or [remote_head[:7]]
    security_alerts.record("deploy", f"{local_head[:7]} -> {remote_head[:7]}, {len(commits)} commit(s). {'; '.join(commits)}")
    if not security_alerts.flush(force=True):
        return False
    state = _read_state()
    _write_state({**_without_refusal(state), "announced": remote_head})  # a refusal from here on is news again
    return True


def _take_back_refusal(remote_head):
    """A refused commit that passes a later try must not be installed while the owner's last news is that it isn't.

    False when the message didn't get out; the update then waits for the next run."""
    state = _read_state()
    if state.get("refused") != remote_head:
        return True
    security_alerts.record("deploy", f"{remote_head[:7]} was refused before, but passes now: it is being installed after all")
    if not security_alerts.flush(force=True):
        return False
    _write_state(_without_refusal(state))
    return True


def _update_to(commit):
    # Exactly the commit that was announced: a pull would fetch again and might bring in newer ones.
    result = _git(["merge", "--ff-only", commit])
    if result.returncode != 0:
        logger.error("Failed to update: " + result.stderr.strip())
    return result.returncode == 0


def _tell_once(entry, remote_head, text):
    """Once per commit, not every 30 minutes through the night; again only after other news about it."""
    state = _read_state()
    if state.get(entry) != remote_head and security_alerts:
        # The reason comes last in the text: it can be long, and a notice is cut off at the end.
        security_alerts.record("deploy.refused", f"{remote_head[:7]} {text}")
        _write_state({**_without_refusal(state), entry: remote_head})


def _refuse(remote_head, why, tried=False):
    logger.error(f"Not updating to {remote_head[:7]}: {why}")
    ran = "its code may have run in the loading test" if tried else "none of its code ran in this try"
    _tell_once("refused", remote_head, f"is not installed for now, the next try is in 30 minutes ({ran}): {why}")


def _wait_for_git(remote_head):
    logger.error(f"Not updating to {remote_head[:7]}: git could not install it")
    _tell_once("waiting", remote_head, "passed its loading test, but git could not install it. It is tried every 30 minutes "
                                       "and will be installed without another notice once git can")


# ── Reboot ──────────────────────────────────────────────────────────────────

def _reboot_if_due(broken=False):
    """New code runs only after a reboot. The backoff can put it off, so it is remembered until the Pi has booted."""
    state = _read_state()
    if "reboot_due" not in state:
        return
    if state["reboot_due"] != _boot_id():
        del state["reboot_due"]
        _write_state(state)
        return
    if not broken:
        if not healthcheck._should_reboot():
            logger.info("Skipping reboot due to backoff, trying again next time")
            return
        healthcheck._record_reboot()
        events.record("pi.reboot", "auto_update: new version")
    logger.info("Rebooting after update...")
    subprocess.run(["sudo", "reboot"])


def main():
    loaded = load()
    if loaded and _in_maintenance():
        logger.info("Maintenance mode (set in the web app), not updating")
        return
    logger.info("Checking for updates...")

    if not _fetch():
        return

    local_head = _get_head("HEAD")
    remote_head = _get_head("origin/main")

    if local_head is None or remote_head is None:
        logger.error("Failed to get commit hashes")
        return

    if local_head == remote_head:
        logger.info("Already up to date")
        _reboot_if_due(broken=not loaded)
        return

    logger.info(f"Update available: {local_head[:7]} -> {remote_head[:7]}")

    why = _why_not(local_head, remote_head)
    if why:
        _refuse(remote_head, why)
        return

    if loaded and not _announce(local_head, remote_head):
        logger.error("Not updating: the notice about it could not be sent")
        return

    why = _why_not_loading(remote_head)
    if why:
        _refuse(remote_head, why, tried=True)
        return

    if loaded and not _take_back_refusal(remote_head):
        logger.error("Not updating: the notice about it could not be sent")
        return

    if not _update_to(remote_head):
        _wait_for_git(remote_head)
        return

    logger.info(f"Update applied successfully: {local_head[:7]} -> {remote_head[:7]}")
    _write_state({"reboot_due": _boot_id()})
    _reboot_if_due(broken=not loaded)


if __name__ == "__main__":
    main()
