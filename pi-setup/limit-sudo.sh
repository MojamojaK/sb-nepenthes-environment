#!/bin/bash
# Limit passwordless sudo for the nepenthes user to the three commands cron needs:
#   healthcheck.py / auto_update.py: `sudo reboot`
#   healthcheck.py: `sudo setcap cap_net_raw,cap_net_admin+eip <venv>/.../bluepy/bluepy-helper`
#   healthcheck.py: `sudo hciconfig hciN down|up`
# Everything else (apt, editing system files, ...) then needs the user's password.
#
# Why: auto_update.py runs whatever lands on main, so passwordless sudo for everything
# turned a push to main into root on this LAN device (security review 2026-12-19).
#
# Run as root on the Pi:  sudo bash pi-setup/limit-sudo.sh [user]
# It stops before changing anything if the user would lose sudo altogether (no password, or
# not in the sudo group). It backs up what it replaces to /root/sudoers-backup-<time>/ and puts
# it back by itself if the result fails visudo or the checks at the end.
# Manual rollback to the state before the first run (the oldest backup):
#   sudo sh -c 'cp -p "$(ls -d /root/sudoers-backup-* | head -1)"/* /etc/sudoers.d/ && visudo -c'
set -euo pipefail

U=${1:-${SUDO_USER:?which user? sudo bash $0 <user>}}
H=$(getent passwd "$U" | cut -d: -f6)
P=$H/bin/nepenthes
F=/etc/sudoers.d/010-$U-nopasswd
B=/root/sudoers-backup-$(date +%Y%m%d-%H%M%S)

[ "$(id -u)" = 0 ] || { echo "STOP: run as root: sudo bash $0"; exit 1; }
[ -n "$H" ] || { echo "STOP: no user $U"; exit 1; }

# 1. The user must keep a way to run everything else: a password plus the sudo group rule.
[ "$(passwd -S "$U" | awk '{print $2}')" = P ] || {
  echo "STOP: $U has no usable password, so it would lose sudo. Set one first: sudo passwd $U"; exit 1; }
[[ " $(id -nG "$U") " == *" sudo "* ]] || {
  echo "STOP: $U is not in the sudo group, so it would lose sudo"; exit 1; }
grep -qE '^[[:space:]]*%sudo[[:space:]]+ALL[[:space:]]*=[[:space:]]*\(ALL(:ALL)?\)[[:space:]]+ALL[[:space:]]*$' /etc/sudoers || {
  echo "STOP: /etc/sudoers has no '%sudo ALL=(ALL:ALL) ALL' line, so $U would lose sudo"; exit 1; }

# 2. The new rule. Arguments are spelled out in full: a `*` in sudoers arguments also matches
# spaces, so `setcap ... *` would let any extra argument through (e.g. cap_setuid on python3).
tmp=$(mktemp)
cat >"$tmp" <<EOF
# Managed by pi-setup/limit-sudo.sh in sb-nepenthes-environment. Only what cron needs.
# Raspberry Pi OS sets timestamp_type=global (010_global-tty), so after the user types their
# password once, any process of theirs (cron, code pulled from main) could sudo without it for
# 15 minutes. Never cache it for this user.
Defaults:$U timestamp_timeout=0
$U ALL=(root) NOPASSWD: /usr/sbin/reboot "", /usr/sbin/setcap cap_net_raw\\,cap_net_admin+eip $P/.venv/lib/python3.[0-9][0-9]/site-packages/bluepy/bluepy-helper, /usr/bin/hciconfig hci[0-9] up, /usr/bin/hciconfig hci[0-9] down
EOF
# With root's own copy of bluepy-helper (harden-pi.sh) nothing the user can write needs setcap any more.
ROOT_HELPER=/usr/local/lib/nepenthes/bluepy-helper
[ ! -x "$ROOT_HELPER" ] || sed -i 's#, /usr/sbin/setcap [^ ]* [^ ]*bluepy-helper##' "$tmp"
visudo -cf "$tmp"

# Other files that give passwordless sudo for everything (Raspberry Pi Imager / cloud-init
# write one, e.g. 90-cloud-init-users) would win over the new rule, so they move out too.
others=$(grep -lE 'NOPASSWD:[[:space:]]*ALL' /etc/sudoers.d/* 2>/dev/null | grep -vxF "$F" || true)

install -d -m 700 "$B"
[ -e "$F" ] && cp -p "$F" "$B/"
for f in $others; do cp -p "$f" "$B/"; done

rollback() {
  echo "FAILED: putting the old sudo files back from $B"
  cp -p "$B"/* /etc/sudoers.d/ 2>/dev/null || true
  [ -e "$B/$(basename "$F")" ] || rm -f "$F"
  visudo -c >/dev/null && echo "Rolled back; nothing changed." || echo "visudo still unhappy: check /etc/sudoers.d by hand"
}
trap rollback ERR

install -m 440 -o root -g root "$tmp" "$F"
rm -f "$tmp"
for f in $others; do rm -f "$f"; echo "moved $f to $B/"; done
visudo -c >/dev/null

# 3. Check it the way cron runs it: as the user, without a terminal, without a password.
as_user() { runuser -u "$U" -- "$@" </dev/null; }
helper=$(find "$P/.venv" -name bluepy-helper 2>/dev/null | head -1)
[ -n "$helper" ] || { echo "no bluepy-helper under $P/.venv"; false; }
cmds=("reboot" "hciconfig hci0 down" "hciconfig hci0 up")
[ -x "$ROOT_HELPER" ] || cmds+=("setcap cap_net_raw,cap_net_admin+eip $helper")
for c in "${cmds[@]}"; do
  # shellcheck disable=SC2086
  as_user sudo -n -l $c >/dev/null || { echo "cron could no longer run: sudo $c"; false; }
  echo "ok, no password needed: sudo $c"
done
if as_user sudo -n true 2>/dev/null; then echo "still passwordless for everything"; false; fi
echo "ok, everything else now asks for $U's password, every time (no caching)"

if grep -nE '^[^#]*NOPASSWD:[[:space:]]*ALL' /etc/sudoers; then
  echo "WARNING: /etc/sudoers itself grants passwordless sudo for everything (left as is)"
fi
trap - ERR
echo "DONE. Backup: $B"
