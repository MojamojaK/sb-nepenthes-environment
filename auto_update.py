#!/usr/bin/env python3

import os
import subprocess

from healthcheck import _should_reboot, _record_reboot
from config.env import MAC_SETTINGS
from config.settings import maintenance_now
from helpers import events, security_alerts
from helpers.logger import setup_logger

logger = setup_logger("auto_update", max_bytes=1_000_000, packages=("helpers", "executors"))

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _git(args):
    result = subprocess.run(
        ["git"] + args,
        cwd=SCRIPT_DIR,
        capture_output=True,
        text=True,
    )
    return result


def _get_local_head():
    result = _git(["rev-parse", "HEAD"])
    return result.stdout.strip() if result.returncode == 0 else None


def _fetch():
    result = _git(["fetch", "origin", "main"])
    if result.returncode != 0:
        logger.error("Failed to fetch: " + result.stderr.strip())
    return result.returncode == 0


def _get_remote_head():
    result = _git(["rev-parse", "origin/main"])
    return result.stdout.strip() if result.returncode == 0 else None


def _announce(local_head, remote_head):
    """Tell the owner about new code before it can run: afterwards it could stop the message.

    False when the message didn't get out; the update then waits for the next run."""
    log = _git(["log", "--format=%h %an: %s", f"{local_head}..{remote_head}"])
    commits = log.stdout.splitlines() or [remote_head[:7]]
    security_alerts.record("deploy", f"{local_head[:7]} -> {remote_head[:7]}, {len(commits)} commit(s). {'; '.join(commits)}")
    return security_alerts.flush(force=True)


def _update_to(commit):
    # Exactly the commit that was announced: a pull would fetch again and might bring in newer ones.
    result = _git(["merge", "--ff-only", commit])
    if result.returncode != 0:
        logger.error("Failed to update: " + result.stderr.strip())
    return result.returncode == 0


def _trigger_reboot():
    logger.info("Rebooting after update...")
    events.record("pi.reboot", "auto_update: new version")
    subprocess.run(["sudo", "reboot"])


def main():
    if MAC_SETTINGS and maintenance_now():
        logger.info("Maintenance mode (set in the web app), not updating")
        return
    logger.info("Checking for updates...")

    if not _fetch():
        return

    local_head = _get_local_head()
    remote_head = _get_remote_head()

    if local_head is None or remote_head is None:
        logger.error("Failed to get commit hashes")
        return

    if local_head == remote_head:
        logger.info("Already up to date")
        return

    logger.info(f"Update available: {local_head[:7]} -> {remote_head[:7]}")

    if not _announce(local_head, remote_head):
        logger.error("Not updating: the notice about it could not be sent")
        return

    if not _update_to(remote_head):
        return

    logger.info("Update applied successfully")

    if _should_reboot():
        _record_reboot()
        _trigger_reboot()
    else:
        logger.info("Skipping reboot due to backoff")


if __name__ == "__main__":
    main()
