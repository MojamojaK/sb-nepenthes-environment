#!/bin/bash
# Three changes that need root (2026-12 security review):
#   1. bluepy-helper, which has network admin rights, moves to a copy only root can change, and passwordless
#      setcap goes away. Until now the user's own copy in .venv was given those rights.
#   2. rpcbind is turned off: it listens on the network, and nothing here uses NFS.
#   3. The boot partition becomes readable by root only from the next boot on: it holds the Wi-Fi password.
#
# Run on the Pi after the code that knows the new path is installed:  sudo bash pi-setup/harden-pi.sh [user]
# Run it again after a bluepy upgrade. nepenthes uses the copy from its next start on.
# Undo 1:  sudo rm -r /usr/local/lib/nepenthes && sudo bash pi-setup/limit-sudo.sh
#      2:  sudo systemctl enable --now rpcbind.socket rpcbind.service
#      3:  sudo cp -p /etc/fstab.before-harden /etc/fstab
set -euo pipefail

U=${1:-${SUDO_USER:?which user? sudo bash $0 <user>}}
[ "$(id -u)" = 0 ] || { echo "Run as root: sudo bash $0"; exit 1; }
P=$(getent passwd "$U" | cut -d: -f6)/bin/nepenthes
grep -q ROOT_BLUEPY_HELPER "$P/config/paths.py" || { echo "STOP: update $P first, this code doesn't know the new helper"; exit 1; }

# 1.
src=$(find "$P/.venv" -name bluepy-helper -type f | head -1)
[ -n "$src" ] || { echo "STOP: no bluepy-helper under $P/.venv"; exit 1; }
D=/usr/local/lib/nepenthes
install -d -m 755 -o root -g root "$D"
install -m 755 -o root -g root "$src" "$D/bluepy-helper.new"
setcap cap_net_raw,cap_net_admin+eip "$D/bluepy-helper.new"
mv "$D/bluepy-helper.new" "$D/bluepy-helper"
getcap "$D/bluepy-helper"
if ! bash "$(dirname "$0")/limit-sudo.sh" "$U"; then
  rm -r "$D"
  echo "FAILED at the sudo rule: the old way stays in use"; exit 1
fi

# 2.
if systemctl list-unit-files rpcbind.socket >/dev/null 2>&1; then
  systemctl disable --now rpcbind.socket rpcbind.service
fi

# 3. Only the usual line is changed, and the old file comes back if the result has a mistake.
if grep -qE '^[^#]+[[:space:]]/boot/firmware[[:space:]]+vfat[[:space:]]+defaults[[:space:]]' /etc/fstab; then
  cp -p /etc/fstab /etc/fstab.before-harden
  sed -i -E 's#^([^\#]+[[:space:]]/boot/firmware[[:space:]]+vfat[[:space:]]+)defaults([[:space:]])#\1defaults,umask=0077\2#' /etc/fstab
  if ! findmnt --verify; then
    cp -p /etc/fstab.before-harden /etc/fstab
    echo "FAILED: fstab put back as it was"; exit 1
  fi
else
  echo "boot partition: already done, or not the usual fstab line; left as is"
fi
echo "DONE. Restart nepenthes or reboot to use all of it."
