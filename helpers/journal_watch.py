"""Reads the system journal for SSH logins, sudo use and password changes (healthcheck calls it every minute).

An alert for: a login with a key and address pair not seen before, refused logins, sudo beyond what cron
runs, a changed password, authorized_keys, account, sudo or sshd file, a cron script that crashed, and a journal that lost its past. Every other login is still
logged off the Pi, so an intruder who becomes root can't erase it.
"""
import datetime
import hashlib
import json
import logging
import os
import re
import subprocess

from config.paths import DATA_DIR
from helpers import security_alerts

logger = logging.getLogger(__name__)

STATE_PATH = os.path.join(DATA_DIR, "journal_watch.json")
AUTHORIZED_KEYS = os.path.expanduser("~/.ssh/authorized_keys")
# Who may log in and use sudo. The user can't read all of them, but may see when they last changed.
ACCOUNT_FILES = ["/etc/passwd", "/etc/shadow", "/etc/group", "/etc/sudoers", "/etc/sudoers.d",
                 "/etc/ssh/sshd_config", "/etc/ssh/sshd_config.d"]
REPEAT = datetime.timedelta(hours=1)  # the same refusal again is not news
JOURNALCTL = ["journalctl", "--quiet", "--no-pager", "--output=json"]
SOURCES = ["-t", "sshd", "-t", "sshd-session", "-t", "sudo", "-t", "passwd", "-t", "nepenthes-cron"]

ACCEPTED = re.compile(r"Accepted (\S+) for (\S+) from (\S+) port \d+ ssh2(?:: \S+ (\S+))?")
# Refused logins. Whoever tries picks the name, and can put a false address in it. sshd says "authenticating" only for
# an account that exists: one word, with the address right after it. Any other name can hold anything, so there the
# address counts only at the end of the message, where nothing the caller chose can follow.
_ADDRESS = r"([0-9a-fA-F.:]+)(?:%\S+)? port \d+"
_ENDED = r"(?:Connection (?:closed|reset) by|Disconnected from|Disconnecting)"
REFUSED_KNOWN = re.compile(rf"{_ENDED} authenticating user \S+ {_ADDRESS}\b")
REFUSED = re.compile(r"(?:error: )?(?:Failed \S+ for|Invalid user|maximum authentication attempts exceeded for|"
                     rf"{_ENDED} invalid user) .* {_ADDRESS}"
                     r"(?: ssh2(?:: \S+ SHA256:\S+)?|: Too many authentication failures)?(?: \[preauth\])?")
SUDO = re.compile(r"\s*(\S+) : (.*?)COMMAND=(.*)", re.DOTALL)
# What healthcheck and auto_update run (pi-setup/limit-sudo.sh allows exactly these without a password)
ROUTINE = re.compile(r"/usr/sbin/reboot|/usr/sbin/setcap cap_net_raw,cap_net_admin\+eip \S+/bluepy-helper|"
                     r"/usr/bin/hciconfig hci\d (?:up|down)")


def _load():
    try:
        with open(STATE_PATH) as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(state):
    tmp = STATE_PATH + ".new"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_PATH)


def _journal(*args):
    result = subprocess.run(JOURNALCTL + list(args), capture_output=True, text=True, errors="replace",
                            timeout=40, check=True)
    entries = []
    for line in result.stdout.splitlines():
        try:
            entries.append(json.loads(line))
        except ValueError:
            pass
    return entries


def _message(entry):
    message = entry.get("MESSAGE")
    if isinstance(message, list):  # journald's form for text with control characters
        return bytes(message).decode("utf-8", "replace")
    return message if isinstance(message, str) else ""


def _once(state, now, kind, detail):
    """An alert that repeats at most once an hour."""
    muted = {k: t for k, t in state.get("muted", {}).items() if now - datetime.datetime.fromisoformat(t) < REPEAT}
    key = f"{kind} {detail}"
    if key not in muted:
        muted[key] = now.isoformat()
        security_alerts.record(kind, detail)
    state["muted"] = muted


def _inspect(message, source, state, now):
    if source in ("sshd", "sshd-session"):
        if m := ACCEPTED.match(message):
            method, user, address, key = m.groups()
            pair = f"{user} {address} {key or method}"
            new = pair not in state.setdefault("known", [])
            if new:
                state["known"].append(pair)
            security_alerts.record("ssh.new_login" if new else "ssh.login",
                                   f"{user} from {address} with {key or method}", alert=new)
        elif m := REFUSED_KNOWN.match(message) or REFUSED.fullmatch(message):
            _once(state, now, "ssh.refused", f"from {m[1]}")
    elif source == "sudo":
        if m := SUDO.match(message):
            user, notes, command = m.groups()
            if re.search("incorrect password|a password is required|NOT in sudoers|command not allowed", notes):
                _once(state, now, "sudo.refused", f"{user}: {command}")
            elif not ROUTINE.fullmatch(command):
                security_alerts.record("sudo.command", f"{user}: {command}")
    elif source == "nepenthes-cron":  # the crontab logs a script that ended with an error
        _once(state, now, "cron.failed", message)
    elif "password changed" in message:
        security_alerts.record("password.changed", message)


def _check_keys(state):
    try:
        with open(AUTHORIZED_KEYS, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
    except OSError:
        digest = "missing"
    if state.get("keys") not in (None, digest):
        security_alerts.record("ssh.keys_changed", "~/.ssh/authorized_keys changed")
    state["keys"] = digest


def _check_accounts(state):
    seen = {}
    for path in ACCOUNT_FILES:
        try:
            info = os.stat(path)
            seen[path] = [info.st_mtime_ns, info.st_size]
        except OSError:
            seen[path] = None
    before = state.get("accounts", seen)
    changed = [path for path in ACCOUNT_FILES if path in before and before[path] != seen[path]]
    if changed:
        security_alerts.record("accounts.changed", ", ".join(changed))
    state["accounts"] = seen


def _new_entries(cursor, last):
    """Entries after the cursor up to `last`; None when the cursor's own entry is gone.

    journalctl reports no error for that: it just starts at the nearest entry left."""
    first = _journal(f"--cursor={cursor}", "--lines=+1")
    if not first or first[0].get("__CURSOR") != cursor:
        return None
    # Entries newer than `last` came in meanwhile; they are read next time.
    return [e for e in _journal(f"--after-cursor={cursor}", *SOURCES)
            if e.get("__SEQNUM_ID") != last.get("__SEQNUM_ID") or int(e["__SEQNUM"]) <= int(last["__SEQNUM"])]


def check(now=None):
    now = now or datetime.datetime.now()
    state = _load()
    newest = _journal("--lines=1")
    if not newest:
        raise RuntimeError("the journal is empty")
    last = newest[-1]
    if "cursor" in state:
        entries = _new_entries(state["cursor"], last)
        if entries is None:
            security_alerts.record("journal.gap", "The last journal entry read is gone: the log was cleared or damaged")
    else:
        entries = None
        security_alerts.record("watch.started", "Watching SSH logins and sudo from now on", alert=False)
    for entry in entries or []:
        _inspect(_message(entry), entry.get("SYSLOG_IDENTIFIER"), state, now)
    _check_keys(state)
    _check_accounts(state)
    state["cursor"] = last["__CURSOR"]
    _save(state)
