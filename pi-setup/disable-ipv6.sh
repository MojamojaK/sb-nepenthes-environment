#!/bin/bash
# Turn IPv6 off on the Pi's Wi-Fi and keep it off across reboots (2026-12-19 security review, risk 13).
# NetworkManager already ignores IPv6 on this Pi, but the kernel still took a public address built
# from the MAC from the router's adverts, and sshd listened on it. The Pi needs only IPv4
# (static <PI_ADDRESS>, gateway <ROUTER_ADDRESS>).
#
#   sudo bash pi-setup/disable-ipv6.sh          # turn IPv6 off on wlan0
#   sudo bash pi-setup/disable-ipv6.sh --undo   # turn it back on
#
# The setting lives in /etc/sysctl.d, which systemd applies to wlan0 whenever it appears.
set -euo pipefail
IF=${IF:-wlan0}
CONF=${CONF:-/etc/sysctl.d/90-nepenthes-no-ipv6.conf}
KEY=${PROC_SYS:-/proc/sys}/net/ipv6/conf/$IF/disable_ipv6

[ "$(id -u)" = 0 ] || { echo "Run as root: sudo bash $0"; exit 1; }
[ -e "$KEY" ] || { echo "No interface $IF; nothing changed"; exit 1; }

if [ "${1:-}" = --undo ]; then
  rm -f "$CONF"
  echo 0 >"$KEY"
  echo "UNDONE: IPv6 is back on $IF; its address returns with the router's next advert"
  exit 0
fi

# The Pi must still reach the internet without IPv6.
if ! ip -4 route show default | grep -q "dev $IF"; then
  echo "No IPv4 default route on $IF; IPv6 left on"
  exit 1
fi

printf '%s\n' \
  "# Written by pi-setup/disable-ipv6.sh (security review risk 13). Undo: sudo bash pi-setup/disable-ipv6.sh --undo" \
  "net.ipv6.conf.$IF.disable_ipv6 = 1" >"$CONF"
chmod 644 "$CONF"
echo 1 >"$KEY"

if ip -6 addr show dev "$IF" scope global | grep -q inet6; then
  echo "FAILED: $IF still has a global IPv6 address"
  exit 1
fi
echo "DONE: no IPv6 on $IF"
