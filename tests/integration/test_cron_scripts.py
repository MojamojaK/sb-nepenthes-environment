"""healthcheck.py and auto_update.py as cron runs them, next to the running loop."""
import subprocess

from tests.integration.world import COOLERS

LOGIN = "Accepted publickey for me from 192.0.2.7 port 50000 ssh2: ED25519 SHA256:madeup"


def git(folder, *args):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args], cwd=folder,
                          check=True, capture_output=True, text=True).stdout.strip()


def programs(pi, name):
    return [args for _, n, args in pi.world.commands if n == name]


def test_first_run_starts_the_loop(pi):
    pi.cron()
    assert programs(pi, "uv") == [["sync"]] and pi.running()
    pi.run(minutes=5, cron=1)
    assert len([a for a in programs(pi, "tmux") if a[0] == "new-session"]) == 1, "and only once"
    assert pi.reboots == 0 and "Heartbeat Timestamp: 2027-03-01T12:0" in pi.log("healthcheck")


def test_a_loop_that_died_is_started_again(pi):
    pi.world.set(temperature=28, humidity=90)
    pi.boot().run(minutes=5)
    pi.kill()
    pi.cron()
    pi.run(minutes=2)
    assert pi.running() and all(pi.world.on[c] for c in COOLERS) and pi.reboots == 0


def test_reboots_back_off_while_bluetooth_stays_dead(pi):
    pi.boot().run(minutes=6)
    pi.world.bluetooth_error = (15, "Not Powered")
    times = []
    pi.run(minutes=16, step=60)
    while len(times) < 4:
        pi.run(minutes=2, step=60, cron=2)
        assert pi.world.now < pi.world.start + 3 * 3600
        if pi.reboots > len(times):
            times.append(pi.world.now)
            pi.kill()
            pi.world.clock.advance(60)
            pi.boot()
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert len(times) >= 3 and gaps == sorted(gaps) and gaps[-1] >= 600, gaps
    assert ["hciconfig", "hci0", "down"] in programs(pi, "sudo") and ["hciconfig", "hci0", "up"] in programs(pi, "sudo")
    pi.world.bluetooth_error = None
    pi.run(minutes=3, cron=1)
    assert not pi.data("reboot_history.json").exists(), "healthy again: the next fault gets its first reboot at once"


def test_login_notices_reach_aws(pi):
    pi.boot().run(minutes=1)
    pi.journal.add("sshd-session", LOGIN)
    pi.journal.add("sshd-session", "Invalid user x from 192.0.2.66 port 1 from 192.0.2.8 port 50001")
    pi.journal.add("sudo", "me : PWD=/ ; USER=root ; COMMAND=/usr/bin/bash x")
    pi.journal.add("sudo", "me : PWD=/ ; USER=root ; COMMAND=/usr/sbin/reboot")
    pi.cron()
    assert [(n["kind"], n["detail"]) for n in pi.aws.notices()] == [
        ("ssh.new_login", "me from 192.0.2.7 with SHA256:madeup"), ("ssh.refused", "from 192.0.2.8"),
        ("sudo.command", "me: /usr/bin/bash x")]
    assert pi.aws.clients.count("basicPubSub") >= 1, "under its own name, or AWS would cut off the loop's connection"
    pi.journal.add("sshd-session", LOGIN)
    pi.cron()
    assert len(pi.aws.notices()) == 3, "the same login again is only logged"
    assert [n["kind"] for n in pi.aws.notices(name="security_log")].count("ssh.login") == 1


def test_notices_wait_while_aws_is_away(pi):
    pi.boot().run(minutes=1)
    pi.aws.down()
    pi.journal.add("sshd-session", LOGIN)
    pi.cron()
    assert pi.aws.notices() == []
    pi.aws.up()
    pi.world.clock.advance(360)
    pi.cron()
    assert [n["kind"] for n in pi.aws.notices()] == ["ssh.new_login"]
    assert pi.aws.notices()[0]["at"] < pi.world.local(pi.world.now - 300).isoformat(), "with the time it happened"


def test_maintenance_from_the_web_app(pi):
    from tests.integration.test_cloud import document, until
    pi.boot().run(minutes=2)
    pi.mac.settings = (5, document(maintenance_until=until(pi, 60)))
    pi.run(minutes=3)
    pi.kill()
    pi.cron()
    assert not pi.running() and "Maintenance mode" in pi.log("healthcheck")
    assert [n["kind"] for n in pi.aws.notices()] == ["maintenance.started"]
    assert pi.script("auto_update.py") == 0 and "not updating" in pi.log("auto_update")
    pi.world.clock.advance(3600)
    pi.cron()
    assert pi.running()


class Github:
    """A repository with this project's files, and the Pi's folder as a clone of it."""

    def __init__(self, pi):
        self.folder = pi.folder / "github"
        (pi.root / ".gitignore").write_text("data/\n.env\n__pycache__/\n")
        git(pi.root, "init", "-q", "-b", "main")
        git(pi.root, "add", "-A")
        git(pi.root, "commit", "-q", "-m", "Before")
        git(pi.folder, "clone", "-q", str(pi.root), "github")
        git(pi.root, "remote", "add", "origin", str(self.folder))

    def push(self, name, text, message):
        (self.folder / name).write_text(text)
        git(self.folder, "add", "-A")
        git(self.folder, "commit", "-q", "-m", message)
        return git(self.folder, "rev-parse", "HEAD")


def test_update_is_announced_then_installed(pi):
    github = Github(pi)
    pi.boot().run(minutes=2)
    assert pi.script("auto_update.py") == 0 and "Already up to date" in pi.log("auto_update")
    told = pi.folder / "told"
    pi.world.on_command, usual = (lambda name, args: usual(name, args)), pi.world.on_command
    health = (github.folder / "healthcheck.py").read_text()
    new = github.push("healthcheck.py", health + f"\nopen({str(told)!r}, 'a').write('ran\\n')\n", "A new check")
    # AWS away: nothing of the new version runs, and nothing is installed
    pi.aws.down()
    assert pi.script("auto_update.py") == 0
    assert not told.exists() and git(pi.root, "rev-parse", "HEAD") != new and pi.reboots == 0
    pi.aws.up()
    assert pi.script("auto_update.py") == 0
    assert git(pi.root, "rev-parse", "HEAD") == new and told.exists() and pi.reboots == 1
    notice, = {n["detail"] for n in pi.aws.notices("deploy")}
    assert "A new check" in notice and new[:7] in notice
    # After the reboot the new version runs
    pi.kill()
    pi.boot().run(minutes=2)
    assert pi.aws.states()[-1][1]["should_heartbeat"]


def test_broken_update_is_refused_and_its_repair_installed(pi):
    github = Github(pi)
    pi.boot().run(minutes=2)
    good = (github.folder / "helpers/events.py").read_text()
    bad = github.push("helpers/events.py", "def (\n", "Oops")
    for _ in range(2):
        assert pi.script("auto_update.py") == 0
    pi.cron()
    assert git(pi.root, "rev-parse", "HEAD") != bad and pi.reboots == 0
    assert [n["kind"] for n in pi.aws.notices()] == ["deploy", "deploy.refused"]
    repaired = github.push("helpers/events.py", good + "\n", "Repair")
    assert pi.script("auto_update.py") == 0
    assert git(pi.root, "rev-parse", "HEAD") == repaired and pi.reboots == 1
