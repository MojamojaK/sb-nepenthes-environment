import subprocess
from unittest.mock import patch

import pytest

import auto_update


@pytest.fixture
def git(monkeypatch):
    calls = []

    def run(args):
        calls.append(args)
        out = {"rev-parse": "b" * 40 if "origin/main" in args else "a" * 40, "log": "bbbbbbb Someone: Change\n"}
        return subprocess.CompletedProcess(args, 0, out.get(args[0], ""), "")
    monkeypatch.setattr(auto_update, "_git", run)
    monkeypatch.setattr(auto_update, "MAC_SETTINGS", False)
    monkeypatch.setattr(auto_update, "_should_reboot", lambda: True)
    monkeypatch.setattr(auto_update, "_record_reboot", lambda: None)
    return calls


def test_new_code_is_announced_before_it_is_installed(git):
    order = []
    with patch.object(auto_update.security_alerts, "record", side_effect=lambda *a: order.append(a)), \
            patch.object(auto_update.security_alerts, "flush", side_effect=lambda force: order.append(len(git)) or True), \
            patch.object(auto_update, "_trigger_reboot") as reboot:
        auto_update.main()
    assert order[0] == ("deploy", "aaaaaaa -> bbbbbbb, 1 commit(s). bbbbbbb Someone: Change")
    # Exactly the announced commit, and only after the notice went out
    assert git[order[1]:] == [["merge", "--ff-only", "b" * 40]]
    reboot.assert_called_once()


def test_no_update_while_the_notice_cannot_be_sent(git):
    with patch.object(auto_update.security_alerts, "flush", return_value=False), \
            patch.object(auto_update, "_trigger_reboot") as reboot:
        auto_update.main()
    assert not any(args[0] == "merge" for args in git)
    reboot.assert_not_called()
