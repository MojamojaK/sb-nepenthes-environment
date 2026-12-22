import datetime
import fcntl
import json
import os
import subprocess

import pytest

import healthcheck

NOW = datetime.datetime.now


@pytest.fixture
def pi(monkeypatch, tmp_path):
    """A Pi whose commands only get written down."""
    class Pi:
        ran, answers = [], {}
        path = tmp_path

        def beat(self, minutes_ago):
            stamp = (NOW() - datetime.timedelta(minutes=minutes_ago)).isoformat()
            (tmp_path / "heartbeat.json").write_text(json.dumps({"timestamp": stamp}))

        def did(self, *words):
            return sum(1 for c in self.ran if all(w in c for w in words))

    p = Pi()
    p.ran, p.answers = [], {"tmux": "321\n", "ps": "9999\n"}
    monkeypatch.setattr(healthcheck, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(healthcheck, "WATCH_OK_PATH", str(tmp_path / "watch_ok.json"))
    monkeypatch.setattr(healthcheck, "MAC_SETTINGS", False)
    monkeypatch.setattr(healthcheck, "MAINTANECE_MODE", False)
    monkeypatch.setattr(healthcheck.journal_watch, "check", lambda: None)
    monkeypatch.setattr(healthcheck.security_alerts, "flush", lambda: True)
    monkeypatch.setattr(healthcheck.events, "record", lambda *a: None)
    monkeypatch.setattr(healthcheck.time, "sleep", lambda s: None)

    def run(command, **options):
        p.ran.append(command)
        assert options["timeout"] > 0
        out = p.answers.get(command[0], "")
        if isinstance(out, Exception):
            raise out
        return subprocess.CompletedProcess(command, 0 if out is not None else 1, out or "", "")
    monkeypatch.setattr(healthcheck.subprocess, "run", run)
    return p


def test_a_fresh_heartbeat_ends_the_backoff(pi):
    pi.beat(1)
    healthcheck._save_reboot_history([NOW().isoformat()])
    healthcheck.main()
    healthcheck.main()
    assert not pi.did("reboot") and not (pi.path / "reboot_history.json").exists()


def test_a_stale_heartbeat_reboots_and_is_remembered(pi):
    pi.beat(4)
    healthcheck.main()
    assert pi.did("sudo", "reboot") == 1 and not pi.did("hciconfig")
    assert len(healthcheck._get_reboot_history()) == 1


def test_no_heartbeat_at_all_reboots(pi):
    healthcheck.main()
    assert pi.did("sudo", "reboot") == 1


def test_a_heartbeat_from_the_future_proves_nothing(pi):
    pi.beat(-60)
    healthcheck.main()
    assert pi.did("sudo", "reboot") == 1


def test_a_loop_that_just_started_gets_time(pi):
    """After a power cut the old heartbeat is long stale before the first new one can be there."""
    pi.beat(60)
    pi.answers["ps"] = "299\n"
    healthcheck.main()
    assert not pi.did("reboot") and not pi.did("hciconfig")
    pi.answers["ps"] = "300\n"
    healthcheck.main()
    assert pi.did("sudo", "reboot") == 1


def test_backoff_grows_and_bluetooth_is_reset_once(pi):
    pi.beat(200)
    for reboots, minutes in ((1, 5), (2, 10), (3, 30), (4, 60), (9, 60)):
        last = lambda m: (NOW() - datetime.timedelta(minutes=m)).isoformat()
        healthcheck._save_reboot_history([last(m) for m in range(minutes + reboots, minutes, -1)][:-1] + [last(minutes - 1)])
        assert healthcheck._should_reboot() is False
        healthcheck._save_reboot_history([last(m) for m in range(minutes + reboots, minutes, -1)])
        assert healthcheck._should_reboot() is True
    healthcheck._save_reboot_history([NOW().isoformat()])
    for _ in range(3):
        healthcheck.main()
    assert not pi.did("sudo", "reboot")
    assert (pi.did("hciconfig", "down"), pi.did("hciconfig", "up")) == (1, 1)


def test_a_half_written_heartbeat_is_read_again(pi, monkeypatch):
    path = pi.path / "heartbeat.json"
    path.write_text("")
    monkeypatch.setattr(healthcheck.time, "sleep", lambda s: pi.beat(0))
    assert healthcheck._get_heartbeat_timestamp() > NOW() - datetime.timedelta(minutes=1)
    monkeypatch.setattr(healthcheck.time, "sleep", lambda s: None)
    for text in ("", "[]", "{}", '{"timestamp": 5}'):
        path.write_text(text)
        assert healthcheck._get_heartbeat_timestamp() == healthcheck.NEVER


@pytest.mark.parametrize("text", ["[]", "{half", '{"reboot_timestamps": ["x"]}', '{"reboot_timestamps": 5}'])
def test_a_damaged_history_is_no_history(pi, text):
    (pi.path / "reboot_history.json").write_text(text)
    assert healthcheck._get_reboot_history() == []


def test_a_reboot_in_the_future_does_not_hold_up_the_next(pi):
    healthcheck._save_reboot_history([(NOW() + datetime.timedelta(days=30)).isoformat()])
    assert healthcheck._should_reboot() is True


def test_old_reboots_are_forgotten(pi):
    healthcheck._save_reboot_history([(NOW() - datetime.timedelta(hours=25)).isoformat()])
    healthcheck._record_reboot()
    assert len(healthcheck._get_reboot_history()) == 1


def test_an_unwritable_card_does_not_stop_it(pi, monkeypatch):
    monkeypatch.setattr(healthcheck, "DATA_DIR", str(pi.path / "none"))
    healthcheck._save_reboot_history([])


def test_a_missing_process_is_started(pi):
    pi.answers.update(tmux=None, pgrep=None, find="/x/bluepy-helper\n")
    healthcheck.main()
    assert pi.did("uv", "sync") == 1 and pi.did("tmux", "new-session") == 1
    assert not pi.did("reboot")


def test_a_process_started_by_hand_is_found(pi):
    pi.answers.update(tmux=None, pgrep="55\n66\n")
    assert healthcheck._get_nepenthes_pid() == 55


def test_commands_that_hang_or_are_missing(pi):
    pi.answers.update(tmux=FileNotFoundError("tmux"), pgrep=subprocess.TimeoutExpired("pgrep", 1),
                      ps=OSError("x"), uv=subprocess.TimeoutExpired("uv", 1))
    assert healthcheck._get_nepenthes_pid() == -1
    assert healthcheck._get_process_age(5) == healthcheck.START_GRACE
    assert healthcheck._uv_sync() is False


def test_setcap_only_without_roots_own_helper(pi, monkeypatch, tmp_path):
    monkeypatch.setattr(healthcheck, "ROOT_BLUEPY_HELPER", str(tmp_path))
    healthcheck._setcap_bluepy()
    assert pi.ran == []
    monkeypatch.setattr(healthcheck, "ROOT_BLUEPY_HELPER", str(tmp_path / "none"))
    healthcheck._setcap_bluepy()
    assert not pi.did("setcap")
    pi.answers["find"] = "/x/bluepy-helper\n"
    healthcheck._setcap_bluepy()
    pi.answers["sudo"] = None
    healthcheck._setcap_bluepy()
    assert pi.did("sudo", "setcap", "/x/bluepy-helper") == 2


def test_two_runs_never_meet(pi):
    with open(pi.path / "healthcheck.lock", "w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        healthcheck.main()
    assert pi.ran == []
    pi.beat(0)
    healthcheck.main()
    assert pi.ran


def test_security_is_watched_in_maintenance_mode_too(pi, monkeypatch):
    seen = []
    monkeypatch.setattr(healthcheck.journal_watch, "check", lambda: seen.append(1))
    monkeypatch.setattr(healthcheck, "MAINTANECE_MODE", True)
    healthcheck.main()
    monkeypatch.setattr(healthcheck, "MAINTANECE_MODE", False)
    monkeypatch.setattr(healthcheck, "MAC_SETTINGS", True)
    monkeypatch.setattr(healthcheck, "maintenance_now", lambda: True)
    healthcheck.main()
    assert seen == [1, 1] and pi.ran == []
    assert (pi.path / "watch_ok.json").exists()


def test_a_failing_journal_does_not_stop_the_health_check(pi, monkeypatch):
    def fail():
        raise RuntimeError
    monkeypatch.setattr(healthcheck.journal_watch, "check", fail)
    pi.beat(4)
    healthcheck.main()
    assert pi.did("sudo", "reboot") == 1
    assert not (pi.path / "watch_ok.json").exists()  # so key-watch hears of it


def test_waits_for_a_new_heartbeat(pi, monkeypatch):
    pi.beat(2)
    naps = []
    monkeypatch.setattr(healthcheck.time, "sleep", lambda s: naps.append(s) or (len(naps) == 3 and pi.beat(0)))
    healthcheck._wait_for_next_heartbeat()
    assert len(naps) == 3
