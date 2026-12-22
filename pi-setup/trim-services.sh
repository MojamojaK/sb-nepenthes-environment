#!/bin/bash
# Turn off what this Pi doesn't need: less that listens on the network, and more free memory.
#   - avahi (announces the Pi on the network), cups (printing), nfs-blkmap: nothing here uses them
#   - PipeWire/WirePlumber (sound): started at every SSH login, about 40 MB of the 426 MB
# Nothing is removed. Afterwards the Pi can't be reached as <name>.local any more, only by its address.
#
#   sudo bash pi-setup/trim-services.sh          # turn them off
#   sudo bash pi-setup/trim-services.sh --undo   # turn them back on
set -euo pipefail

SYSTEM="avahi-daemon.socket avahi-daemon.service cups.socket cups.path cups.service nfs-blkmap.service"
USER_UNITS="pipewire.socket pipewire.service pipewire-pulse.socket pipewire-pulse.service wireplumber.service"

[ "$(id -u)" = 0 ] || { echo "Run as root: sudo bash $0"; exit 1; }

known() { systemctl ${2:-} list-unit-files "$1" --no-legend 2>/dev/null | grep -q .; }

if [ "${1:-}" = --undo ]; then
  for u in $SYSTEM; do known "$u" && systemctl unmask "$u" && systemctl enable --now "$u" || true; done
  for u in $USER_UNITS; do known "$u" --global && systemctl --global unmask "$u" || true; done
  echo "UNDONE"
  exit 0
fi

# Masked, not only disabled: cups and avahi are otherwise started again by their sockets
for u in $SYSTEM; do
  if known "$u"; then systemctl disable --now "$u" 2>/dev/null || true; systemctl mask "$u"; fi
done
for u in $USER_UNITS; do
  if known "$u" --global; then systemctl --global mask "$u"; fi
done

echo "Still listening on the network (expected: only port 22):"
ss -tulnH | awk '{print "  " $1, $5}'
echo "DONE. Sound stays off from the next login on."
