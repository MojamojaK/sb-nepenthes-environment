import pathlib
import subprocess

import pytest

SCRIPTS = sorted((pathlib.Path(__file__).resolve().parent.parent / "pi-setup").glob("*.sh"))


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_are_valid_bash(script):
    assert subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode == 0


@pytest.mark.parametrize("works", [True, False])
def test_a_failed_setup_leaves_no_secrets_on_the_boot_partition(tmp_path, works):
    text = next(p for p in SCRIPTS if p.name == "firstboot.sh").read_text()
    trap = text[text.index("keep_secrets_private() {"):text.index("trap keep_secrets_private EXIT")]
    trap = trap.replace("/root/", f"{tmp_path}/root/")
    staged = tmp_path / "boot" / "nepenthes-setup"
    staged.mkdir(parents=True)
    (tmp_path / "root").mkdir()
    (staged / ".env").write_text("x")
    step = f"rm -rf {staged}" if works else "false"
    subprocess.run(["bash", "-c", f"set -euo pipefail\nS={staged}\n{trap}\ntrap keep_secrets_private EXIT\n{step}"], capture_output=True)
    assert not staged.exists()
    kept = tmp_path / "root" / "nepenthes-setup" / ".env"
    assert kept.exists() is not works
    if not works:
        assert kept.stat().st_mode & 0o077 == 0


def test_the_crontab_it_writes():
    text = next(p for p in SCRIPTS if p.name == "firstboot.sh").read_text()
    block = text[text.index("as_user 'crontab -' <<EOF"):]
    block = block[:block.index("\nEOF\n") + 5].replace("as_user 'crontab -'", "cat")
    crontab = subprocess.run(["bash", "-c", f"H=/home/me\n{block}"], capture_output=True, text=True).stdout.splitlines()
    assert crontab[:3] == ["PATH=/home/me/.local/bin:/usr/local/bin:/usr/bin:/bin", "UV_NO_DEV=1", "UV_NO_SYNC=1"]
    assert crontab[3] == ('* * * * * cd ~/bin/nepenthes && uv run healthcheck.py || '
                          'logger -t nepenthes-cron "healthcheck.py failed ($?)"')
    assert crontab[4].startswith("*/30 * * * * cd ~/bin/nepenthes && uv run auto_update.py ||")
