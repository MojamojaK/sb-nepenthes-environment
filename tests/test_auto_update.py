"""With a real git repository: a "GitHub", the Pi's clone of it, and an owner who gets the notices."""
import subprocess
import sys

import pytest

import auto_update
from helpers import security_alerts

GOOD = {
    "healthcheck.py": "import helpers.thing\n",
    "auto_update.py": "def load():\n    return True\n",
    "nepenthes.py": "import a_package_that_comes_with_uv_sync\n",
    "helpers/thing.py": "x = 1\n",
}


def git(folder, *args):
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=folder, check=True,
                          capture_output=True, text=True).stdout.strip()


class World:
    def __init__(self, tmp_path):
        self.origin, self.pi = tmp_path / "origin", tmp_path / "pi"
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        self.push(GOOD)
        git(tmp_path, "clone", "-q", str(self.origin), "pi")
        (self.pi / "data").mkdir()
        self.notices, self.reboots, self.may_reboot, self.delivered = [], [], True, True

    def push(self, files, message="Change", amend=False):
        for name, text in files.items():
            (self.origin / name).parent.mkdir(exist_ok=True)
            (self.origin / name).write_text(text)
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-q", "-m", message, *(["--amend"] if amend else []))

    def up_to_date(self):
        return git(self.pi, "rev-parse", "HEAD") == git(self.origin, "rev-parse", "HEAD")

    def kinds(self):
        return [k for k, _ in self.notices]


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = World(tmp_path)
    boot = tmp_path / "boot_id"
    boot.write_text("first")
    w.boot = boot
    monkeypatch.setattr(auto_update, "SCRIPT_DIR", str(w.pi))
    monkeypatch.setattr(auto_update, "STATE_PATH", str(w.pi / "data" / "update_state.json"))
    monkeypatch.setattr(auto_update, "BOOT_ID_PATH", str(boot))
    monkeypatch.setattr(auto_update, "_in_maintenance", lambda: False)
    auto_update.load()
    monkeypatch.setattr(security_alerts, "record", lambda kind, detail, alert=True: w.notices.append((kind, detail)))
    monkeypatch.setattr(security_alerts, "flush", lambda force=False: w.delivered)
    monkeypatch.setattr(auto_update.healthcheck, "_should_reboot", lambda: w.may_reboot)
    monkeypatch.setattr(auto_update.healthcheck, "_record_reboot", lambda: None)
    monkeypatch.setattr(auto_update.events, "record", lambda *a: None)
    real = subprocess.run

    def run(command, **options):
        if command[0] == "sudo":
            w.reboots.append(command)
            return subprocess.CompletedProcess(command, 0)
        if command[0] == "logger":
            return subprocess.CompletedProcess(command, 0)
        return real(command, **options)
    monkeypatch.setattr(auto_update.subprocess, "run", run)
    return w


def test_nothing_new(world):
    auto_update.main()
    assert world.notices == [] and world.reboots == []


def test_a_good_commit_is_announced_installed_and_started(world):
    world.push({"helpers/thing.py": "x = 2\n"})
    auto_update.main()
    assert world.kinds() == ["deploy"] and "T: Change" in world.notices[0][1]
    assert world.up_to_date() and len(world.reboots) == 1


def test_no_update_while_the_notice_cannot_be_sent(world):
    world.push({"helpers/thing.py": "x = 2\n"})
    world.delivered = False
    auto_update.main()
    assert not world.up_to_date() and world.reboots == []


@pytest.mark.parametrize("files,reason", [
    ({"healthcheck.py": "def (\n"}, "doesn't load"),
    ({"nepenthes.py": "def (\n"}, "doesn't load"),
    ({"healthcheck.py": "import helpers.missing\n"}, "helpers.missing"),
    ({"auto_update.py": "def load():\n    return False\n"}, "doesn't load"),
])
def test_a_commit_that_does_not_load_is_refused_once_and_its_repair_installed(world, files, reason):
    world.push(files)
    for _ in range(3):
        auto_update.main()
    assert world.kinds() == ["deploy", "deploy.refused"] and reason in world.notices[1][1]
    assert not world.up_to_date() and world.reboots == []
    world.push(GOOD, "Repair")
    auto_update.main()
    assert world.kinds() == ["deploy", "deploy.refused", "deploy"] and world.up_to_date()


@pytest.mark.parametrize("name", ["healthcheck.py", "auto_update.py", "compileall.py"])
def test_nothing_of_a_new_version_runs_before_the_owner_was_told(world, monkeypatch, tmp_path, name):
    ran = tmp_path / "ran"
    seen_when_told = []
    world.push({name: f"open({str(ran)!r}, 'w').close()\n" + GOOD.get(name, "def compile_dir(*a, **k):\n    return True\n")})

    def flush(force=False):
        seen_when_told.append(ran.exists())
        return world.delivered
    monkeypatch.setattr(security_alerts, "flush", flush)
    world.delivered = False
    auto_update.main()
    assert seen_when_told == [False] and not ran.exists()
    world.delivered = True
    auto_update.main()
    assert seen_when_told == [False, False] and ran.exists() and world.up_to_date()


def test_a_commit_that_hangs_while_loading(world, monkeypatch):
    world.push({"healthcheck.py": "import time\ntime.sleep(60)\n"})
    monkeypatch.setattr(auto_update, "GIT_TIMEOUT", 3)
    auto_update.main()
    assert "hangs" in world.notices[1][1] and not world.up_to_date()


def fail_loading(monkeypatch, times):
    """The loading test fails this many times, as on a slow Pi, and is the real one after that."""
    real, left = auto_update._why_not_loading, [times]

    def check(commit):
        left[0] -= 1
        return "the new version hangs while loading" if left[0] >= 0 else real(commit)
    monkeypatch.setattr(auto_update, "_why_not_loading", check)
    return left


def test_a_refused_commit_that_passes_later_is_not_installed_silently(world, monkeypatch):
    fail_loading(monkeypatch, 2)
    world.push({"helpers/thing.py": "x = 2\n"})
    auto_update.main()
    auto_update.main()
    assert world.kinds() == ["deploy", "deploy.refused"] and not world.up_to_date()
    assert "next try" in world.notices[1][1] and "may have run" in world.notices[1][1]
    world.delivered = False
    auto_update.main()
    assert not world.up_to_date() and world.reboots == []
    world.delivered = True
    auto_update.main()
    assert world.kinds()[-1] == "deploy" and "after all" in world.notices[-1][1]
    assert world.up_to_date() and len(world.reboots) == 1


def test_the_last_news_is_true_while_git_cannot_install(world, monkeypatch):
    fails = fail_loading(monkeypatch, 1)
    world.push({"helpers/thing.py": "x = 2\n"})
    real = auto_update._update_to
    monkeypatch.setattr(auto_update, "_update_to", lambda commit: False)
    for _ in range(4):
        auto_update.main()
    told = ["deploy", "deploy.refused", "deploy", "deploy.refused"]
    assert world.kinds() == told and "without another notice" in world.notices[-1][1]
    # It fails its test again: that is news, and so is the next pass
    fails[0] = 2
    for _ in range(4):
        auto_update.main()
    told += ["deploy.refused", "deploy", "deploy.refused"]
    assert world.kinds() == told and not world.up_to_date()
    monkeypatch.setattr(auto_update, "_update_to", real)
    auto_update.main()
    assert world.kinds() == told and world.up_to_date()


def test_a_commit_refused_before_it_was_announced(world, monkeypatch):
    """First for a file edited on the Pi, then by the loading test: both are told, and so is the installation."""
    fail_loading(monkeypatch, 1)
    (world.pi / "healthcheck.py").write_text("MAINTENANCE = True\n")
    world.push({"healthcheck.py": "import helpers.thing\nx = 3\n"})
    auto_update.main()
    assert "none of its code ran" in world.notices[0][1]
    git(world.pi, "checkout", "healthcheck.py")
    auto_update.main()
    auto_update.main()
    assert world.kinds() == ["deploy.refused", "deploy", "deploy.refused", "deploy"] and world.up_to_date()


def test_a_file_edited_on_the_pi_alerts_once_not_every_half_hour(world):
    (world.pi / "healthcheck.py").write_text("MAINTENANCE = True\n")
    world.push({"healthcheck.py": "import helpers.thing\nx = 3\n"})
    for _ in range(4):
        auto_update.main()
    assert world.kinds() == ["deploy.refused"] and "healthcheck.py" in world.notices[0][1]
    assert (world.pi / "healthcheck.py").read_text() == "MAINTENANCE = True\n"


def test_an_edited_file_the_update_leaves_alone_is_no_obstacle(world):
    (world.pi / "healthcheck.py").write_text("MAINTENANCE = True\n")
    world.push({"helpers/thing.py": "x = 2\n"})
    auto_update.main()
    assert world.up_to_date()


def test_a_rewritten_main_is_refused(world):
    world.push({"helpers/thing.py": "x = 5\n"}, amend=True)
    auto_update.main()
    assert "rewritten" in world.notices[0][1] and world.reboots == []


def test_the_reboot_is_made_up_for_after_the_backoff(world):
    world.push({"helpers/thing.py": "x = 2\n"})
    world.may_reboot = False
    auto_update.main()
    auto_update.main()
    assert world.up_to_date() and world.reboots == []
    world.may_reboot = True
    auto_update.main()
    assert len(world.reboots) == 1
    world.boot.write_text("second")
    auto_update.main()
    auto_update.main()
    assert len(world.reboots) == 1


def test_a_broken_installed_version_still_gets_its_repair(world, monkeypatch):
    world.push({"helpers/thing.py": "x = 2\n"}, "Repair")
    monkeypatch.setattr(auto_update, "load", lambda: False)
    auto_update.main()
    assert world.up_to_date() and len(world.reboots) == 1


def test_git_trouble_changes_nothing(world, monkeypatch):
    world.push({"helpers/thing.py": "x = 2\n"})
    real = auto_update._git
    for broken in ("fetch", "rev-parse", "archive", "merge"):
        monkeypatch.setattr(auto_update, "_git", lambda args, text=True: subprocess.CompletedProcess(args, 1, "", "no")
                            if args[0] == broken else real(args, text))
        auto_update.main()
    assert not world.up_to_date() and world.reboots == []


def test_git_that_hangs(monkeypatch):
    def hang(*a, **k):
        raise subprocess.TimeoutExpired("git", 1)
    monkeypatch.setattr(auto_update.subprocess, "run", hang)
    assert auto_update._git(["fetch"]).returncode == 1


def test_not_during_maintenance(world, monkeypatch):
    world.push({"helpers/thing.py": "x = 2\n"})
    monkeypatch.setattr(auto_update, "_in_maintenance", lambda: True)
    auto_update.main()
    assert not world.up_to_date()


def test_maintenance_comes_from_the_settings():
    assert not auto_update._in_maintenance()


def test_our_own_broken_modules_do_not_stop_the_script(monkeypatch):
    said = []
    monkeypatch.setattr(auto_update, "logger", auto_update._PlainLog())
    monkeypatch.setattr(auto_update.subprocess, "run", lambda command, **k: said.append(command))
    monkeypatch.setitem(sys.modules, "healthcheck", None)
    assert auto_update.load() is False
    assert said[0][:3] == ["logger", "-t", "nepenthes-cron"] and "broken" in said[0][3]


def test_loading_it_needs_none_of_our_modules():
    code = "import sys, auto_update; sys.exit(any(m.split('.')[0] in ('healthcheck', 'helpers', 'config') for m in sys.modules))"
    assert subprocess.run([sys.executable, "-c", code], cwd=auto_update.SCRIPT_DIR).returncode == 0


def test_state_file_trouble(monkeypatch, tmp_path):
    path = tmp_path / "state.json"
    monkeypatch.setattr(auto_update, "STATE_PATH", str(path))
    monkeypatch.setattr(auto_update, "BOOT_ID_PATH", str(tmp_path / "none"))
    path.write_text("[]")
    assert auto_update._read_state() == {}
    path.write_text("{half")
    assert auto_update._read_state() == {}
    monkeypatch.setattr(auto_update, "STATE_PATH", str(tmp_path / "none" / "x"))
    auto_update._write_state({"a": 1})
    assert auto_update._boot_id() is None
