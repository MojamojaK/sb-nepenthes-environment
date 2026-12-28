import datetime
import json
import subprocess

import pytest

from helpers import journal_watch, security_alerts

NOW = datetime.datetime(2026, 12, 22, 12, 0)
KEY = "SHA256:abc"


class Journal:
    """Stands in for journalctl, which starts at the nearest entry when the cursor's own is gone."""

    def __init__(self):
        self.entries = []
        self.arrives_during_check = None
        self.add("kernel", "boot")

    def add(self, source, message):
        n = self.entries[-1]["n"] + 1 if self.entries else 1
        self.entries.append({"n": n, "__CURSOR": f"c{n}", "__SEQNUM": str(n), "__SEQNUM_ID": "s",
                             "SYSLOG_IDENTIFIER": source, "MESSAGE": message})

    def run(self, command, **_):
        args = {a.split("=")[0]: a.split("=", 1)[1] for a in command if a.startswith("--") and "=" in a}
        found = self.entries
        if "--cursor" in args:
            found = [e for e in found if e["n"] >= int(args["--cursor"][1:])][:1]
        elif "--after-cursor" in args:
            found = [e for e in found if e["n"] > int(args["--after-cursor"][1:]) and e["SYSLOG_IDENTIFIER"] in command]
        elif "--lines" in args:
            found = found[-1:]
        out = "".join(json.dumps(e) + "\n" for e in found) + "half a li\n"
        if "--lines" in args and "--cursor" not in args and self.arrives_during_check:
            self.add(*self.arrives_during_check)
            self.arrives_during_check = None
        return subprocess.CompletedProcess(command, 0, out, "")


@pytest.fixture
def journal(monkeypatch, tmp_path):
    j = Journal()
    monkeypatch.setattr(journal_watch.subprocess, "run", j.run)
    monkeypatch.setattr(journal_watch, "STATE_PATH", str(tmp_path / "journal_watch.json"))
    keys = tmp_path / "authorized_keys"
    keys.write_text("key 1")
    monkeypatch.setattr(journal_watch, "AUTHORIZED_KEYS", str(keys))
    j.keys = keys
    j.sudoers = tmp_path / "sudoers.d"
    j.sudoers.mkdir()
    monkeypatch.setattr(journal_watch, "ACCOUNT_FILES", [str(j.sudoers), str(tmp_path / "missing")])
    return j


@pytest.fixture
def notices(monkeypatch):
    seen = []
    monkeypatch.setattr(security_alerts, "record", lambda kind, detail, alert=True: seen.append((kind, detail, alert)))
    return seen


@pytest.fixture
def watching(journal, notices):
    journal_watch.check(NOW)
    notices.clear()
    return journal


def login(address="10.0.0.2", key=KEY):
    return ("sshd-session", f"Accepted publickey for me from {address} port 5 ssh2: ED25519 {key}")


def test_first_run_starts_from_now(journal, notices):
    journal.add(*login())
    journal_watch.check(NOW)
    assert notices == [("watch.started", "Watching SSH logins and sudo from now on", False)]


def test_new_key_or_address_alerts_and_known_ones_are_logged(watching, notices):
    for args in ({}, {}, {"address": "10.0.0.3"}, {"key": "SHA256:other"}):
        watching.add(*login(**args))
    journal_watch.check()
    assert [(kind, alert) for kind, _, alert in notices] == [
        ("ssh.new_login", True), ("ssh.login", False), ("ssh.new_login", True), ("ssh.new_login", True)]
    assert notices[0][1] == f"me from 10.0.0.2 with {KEY}"
    notices.clear()
    journal_watch.check(NOW)
    assert notices == []


def test_password_login_has_no_key(watching, notices):
    watching.add("sshd", "Accepted password for me from 10.0.0.9 port 5 ssh2")
    journal_watch.check(NOW)
    assert notices == [("ssh.new_login", "me from 10.0.0.9 with password", True)]


@pytest.mark.parametrize("message", [
    "Failed password for me from 10.0.0.9 port 5 ssh2",
    "Failed password for invalid user root from 10.0.0.9 port 5 ssh2",
    "Invalid user admin from 10.0.0.9 port 5",
    "Connection closed by authenticating user me 10.0.0.9 port 5 [preauth]",
    "Disconnected from authenticating user me 10.0.0.9 port 5 [preauth]",
    "Connection closed by invalid user  10.0.0.9 port 5 [preauth]",
    "Connection reset by authenticating user me 10.0.0.9 port 5 [preauth]",
    "Connection reset by invalid user admin 10.0.0.9 port 5 [preauth]",
    "Failed publickey for me from 10.0.0.9 port 5 ssh2: ED25519 SHA256:abc",
    "error: maximum authentication attempts exceeded for me from 10.0.0.9 port 5 ssh2 [preauth]",
    "error: maximum authentication attempts exceeded for invalid user root from 10.0.0.9 port 5 ssh2 [preauth]",
    "Disconnecting authenticating user me 10.0.0.9 port 5: Too many authentication failures [preauth]",
    # A false address in the name, or in what the caller sends later
    "Invalid user x from 10.6.6.6 port 7 from 10.0.0.9 port 5",
    "Invalid user from 10.6.6.6 port 7 ssh2 from 10.0.0.9 port 5",
    "Failed password for invalid user x from 10.6.6.6 port 7 ssh2 from 10.0.0.9 port 5 ssh2",
    "Connection closed by invalid user x 10.6.6.6 port 7 [preauth] 10.0.0.9 port 5 [preauth]",
    "Disconnecting invalid user 10.6.6.6 port 7: Too many authentication failures 10.0.0.9 port 5: "
    "Too many authentication failures [preauth]",
    "Disconnecting authenticating user me 10.0.0.9 port 5: Change of username or service not allowed: "
    "(me,ssh-connection) -> (x 10.6.6.6 port 7,ssh-connection) [preauth]",
])
def test_refused_login_alerts_once_an_hour(watching, notices, message):
    watching.add("sshd-session", message)
    watching.add("sshd-session", message)
    journal_watch.check(NOW)
    assert notices == [("ssh.refused", "from 10.0.0.9", True)]
    watching.add("sshd-session", message)
    journal_watch.check(NOW + datetime.timedelta(minutes=59))
    assert len(notices) == 1
    watching.add("sshd-session", message)
    journal_watch.check(NOW + datetime.timedelta(minutes=61))
    assert len(notices) == 2


@pytest.mark.parametrize("message", [
    # The end is the caller's own text, so the address can't be told; sshd logs "Invalid user" or the end of the
    # connection too, and that gives the notice.
    "Failed publickey for me from 10.0.0.9 port 5 ssh2: ED25519-CERT SHA256:abc ID x from 10.6.6.6 port 7 ssh2 "
    "(serial 0) CA ED25519 SHA256:def",
    "Disconnecting invalid user x 10.0.0.9 port 5: Change of username or service not allowed: "
    "(x,ssh-connection) -> (y 10.6.6.6 port 7,ssh-connection) [preauth]",
])
def test_no_address_is_better_than_a_false_one(watching, notices, message):
    watching.add("sshd-session", message)
    journal_watch.check(NOW)
    assert notices == []


SUDO = "me : PWD=/home/me ; USER=root ; COMMAND="


@pytest.mark.parametrize("command", [
    "/usr/sbin/reboot", "/usr/bin/hciconfig hci0 up", "/usr/bin/hciconfig hci0 down",
    "/usr/sbin/setcap cap_net_raw,cap_net_admin+eip /home/me/.venv/bluepy/bluepy-helper",
])
def test_what_cron_runs_is_quiet(watching, notices, command):
    watching.add("sudo", SUDO + command)
    journal_watch.check(NOW)
    assert notices == []


@pytest.mark.parametrize("message, notice", [
    (SUDO + "/usr/bin/bash x", ("sudo.command", "me: /usr/bin/bash x", True)),
    (SUDO + "/usr/sbin/reboot --force", ("sudo.command", "me: /usr/sbin/reboot --force", True)),
    ("me : a password is required ; PWD=/ ; USER=root ; COMMAND=/usr/bin/true", ("sudo.refused", "me: /usr/bin/true", True)),
    ("me : 3 incorrect password attempts ; TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/usr/sbin/reboot",
     ("sudo.refused", "me: /usr/sbin/reboot", True)),
])
def test_other_sudo_use_alerts(watching, notices, message, notice):
    watching.add("sudo", message)
    journal_watch.check(NOW)
    assert notices == [notice]


def test_password_change_alerts_and_noise_does_not(watching, notices):
    watching.add("passwd", "pam_unix(passwd:chauthtok): password changed for me")
    watching.add("passwd", "gkr-pam: couldn't update the login keyring password")
    watching.add("sudo", "pam_unix(sudo:session): session closed for user root")
    watching.add("sshd", "Server listening on 0.0.0.0 port 22.")
    watching.add("sshd", None)
    journal_watch.check(NOW)
    assert [kind for kind, *_ in notices] == ["password.changed"]


def test_crashed_cron_script_alerts_once_an_hour(watching, notices):
    watching.add("nepenthes-cron", "auto_update.py failed (1)")
    watching.add("nepenthes-cron", "auto_update.py failed (1)")
    journal_watch.check(NOW)
    assert notices == [("cron.failed", "auto_update.py failed (1)", True)]


def test_message_with_control_characters_arrives_as_bytes(watching, notices):
    watching.add("sudo", list((SUDO + "/bin/x\x1b").encode()))
    journal_watch.check(NOW)
    assert notices == [("sudo.command", "me: /bin/x\x1b", True)]


def test_cleared_journal_alerts_then_watching_goes_on(watching, notices):
    watching.add("kernel", "x")
    del watching.entries[0]
    journal_watch.check(NOW)
    assert [kind for kind, *_ in notices] == ["journal.gap"]
    watching.add(*login())
    journal_watch.check(NOW)
    assert [kind for kind, *_ in notices] == ["journal.gap", "ssh.new_login"]


def test_login_during_the_check_is_reported_once(watching, notices):
    watching.arrives_during_check = login()
    journal_watch.check(NOW)
    assert notices == []
    journal_watch.check(NOW)
    journal_watch.check(NOW)
    assert [kind for kind, *_ in notices] == ["ssh.new_login"]


def test_changed_and_missing_authorized_keys(watching, notices):
    watching.keys.write_text("key 1\nkey 2")
    journal_watch.check(NOW)
    watching.keys.unlink()
    journal_watch.check(NOW)
    journal_watch.check(NOW)
    assert [kind for kind, *_ in notices] == ["ssh.keys_changed"] * 2


def test_changed_account_files_alert_once(watching, notices):
    (watching.sudoers / "extra").write_text("x")
    journal_watch.check(NOW)
    journal_watch.check(NOW)
    assert notices == [("accounts.changed", str(watching.sudoers), True)]


def test_damaged_state_starts_over(watching, notices):
    for text in ("[]", "{"):
        with open(journal_watch.STATE_PATH, "w") as f:
            f.write(text)
        journal_watch.check(NOW)
    assert [kind for kind, *_ in notices] == ["watch.started"] * 2


def test_empty_journal_is_an_error(journal):
    journal.entries = []
    with pytest.raises(RuntimeError):
        journal_watch.check(NOW)
