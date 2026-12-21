"""The Pi only allows passwordless sudo for what pi-setup/limit-sudo.sh lists, so any
`sudo` the code runs from cron must be in that rule, or it fails on the Pi."""

import ast
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
RULE_SCRIPT = ROOT / "pi-setup" / "limit-sudo.sh"


def _sudo_commands_in_code():
    """Every ["sudo", "<cmd>", ...] list literal in the project's Python code."""
    found = set()
    for path in ROOT.rglob("*.py"):
        if any(part in {".venv", "tests"} for part in path.relative_to(ROOT).parts):
            continue
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.List) and len(node.elts) >= 2:
                first, second = node.elts[0], node.elts[1]
                if (isinstance(first, ast.Constant) and first.value == "sudo"
                        and isinstance(second, ast.Constant)):
                    found.add(second.value)
    return found


def _commands_in_rule():
    rule = next(line for line in RULE_SCRIPT.read_text().splitlines()
                if "NOPASSWD:" in line and not line.lstrip().startswith("#"))
    entries = rule.split("NOPASSWD:", 1)[1].split(", ")
    return {pathlib.PurePosixPath(entry.split()[0]).name for entry in entries}


def test_code_only_sudos_what_the_rule_allows():
    used = _sudo_commands_in_code()
    assert used, "expected healthcheck/auto_update to use sudo"
    assert used <= _commands_in_rule()


def test_rule_has_no_open_ended_arguments():
    # A `*` in sudoers arguments also matches spaces, so it would let extra arguments through.
    rule = next(line for line in RULE_SCRIPT.read_text().splitlines()
                if "NOPASSWD:" in line and not line.lstrip().startswith("#"))
    assert "*" not in rule
    assert re.search(r"/usr/sbin/reboot \"\"", rule)


def test_password_is_never_cached_for_the_user():
    # Raspberry Pi OS's timestamp_type=global would otherwise let cron reuse a typed password.
    assert "Defaults:$U timestamp_timeout=0" in RULE_SCRIPT.read_text()


def test_setcap_can_be_taken_out_of_the_rule():
    # harden-pi.sh makes a root-owned helper; limit-sudo.sh then drops setcap with this expression.
    script = RULE_SCRIPT.read_text()
    pattern = re.search(r"sed -i 's#(.+?)##'", script).group(1)
    rule = next(line for line in script.splitlines() if "NOPASSWD:" in line and not line.lstrip().startswith("#"))
    left = re.sub(pattern, "", rule.replace("\\\\,", "\\,").replace("$P", "/home/me/bin/nepenthes"))
    assert "setcap" not in left and left.count("/usr/") == 3
