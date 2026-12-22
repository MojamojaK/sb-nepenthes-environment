#!/bin/bash
# First-boot setup for nepenthes on a fresh Raspberry Pi OS Lite (trixie).
# Run once as root by cloud-init (runcmd in /boot/firmware/user-data).
# Expects the secrets and state files next to this script; deletes them when done.
# Staging the SD card is described in CLAUDE.md ("Fresh install").
set -euxo pipefail
exec >>/var/log/nepenthes-setup.log 2>&1
date

U=$(id -nu 1000)  # the user made in Raspberry Pi Imager
H=/home/$U
S=/boot/firmware/nepenthes-setup
P=$H/bin/nepenthes
as_user() { runuser -l "$U" -c "$1"; }

# If a step fails, the secrets must not stay on the boot partition, which any computer can read. Kept for root, to
# try again: mv /root/nepenthes-setup /boot/firmware/ && bash /boot/firmware/nepenthes-setup/setup.sh
keep_secrets_private() {
  [ -d "$S" ] || return 0
  rm -rf /root/nepenthes-setup
  cp -r "$S" /root/nepenthes-setup && chmod -R go= /root/nepenthes-setup && rm -rf "$S"
  echo "NEPENTHES SETUP FAILED; the secrets are in /root/nepenthes-setup now"
}
trap keep_secrets_private EXIT

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y git tmux libcap2-bin bluez libglib2.0-0t64 curl rfkill
usermod -aG bluetooth "$U"
# Fresh images ship with Bluetooth soft-blocked; systemd-rfkill keeps the unblock across reboots
rfkill unblock bluetooth

# Keep the journal across reboots (Raspberry Pi OS defaults to RAM only), capped for the SD card
mkdir -p /etc/systemd/journald.conf.d
cat >/etc/systemd/journald.conf.d/50-persistent.conf <<'EOF'
# Keep the journal across reboots (overrides 40-rpi-volatile-storage.conf) so unexpected
# reboots can be diagnosed. Capped so it cannot fill the SD card.
[Journal]
Storage=persistent
SystemMaxUse=100M
SystemMaxFileSize=10M
SystemKeepFree=2G
MaxRetentionSec=1month
SyncIntervalSec=1m
EOF
systemctl restart systemd-journald

# AWS IoT cert/key/CA
install -d -m 700 -o "$U" -g "$U" "$H/.config"
install -m 600 -o "$U" -g "$U" "$S/N_home.cert.pem" "$S/N_home.private.key" "$S/root-CA.crt" "$H/.config/"

# uv + project (public repo, HTTPS, no GitHub key needed)
as_user 'curl -LsSf https://astral.sh/uv/install.sh | sh'
as_user "mkdir -p ~/bin && git clone https://github.com/MojamojaK/sb-nepenthes-environment.git $P"
install -m 600 -o "$U" -g "$U" "$S/.env" "$P/.env"
install -d -o "$U" -g "$U" "$P/data"
install -m 644 -o "$U" -g "$U" "$S"/data/*.json "$P/data/"
as_user "cd $P && UV_NO_DEV=1 ~/.local/bin/uv sync"
setcap cap_net_raw,cap_net_admin+eip "$(find "$P/.venv" -name bluepy-helper)"
getcap "$(find "$P/.venv" -name bluepy-helper)"

# Passwordless sudo only for what cron needs (reboot, setcap on bluepy-helper, hciconfig up/down).
# This Pi runs whatever lands on main, so full passwordless sudo would make a push to main root.
# limit-sudo.sh also removes the NOPASSWD:ALL file Raspberry Pi Imager/cloud-init writes. It needs the
# user to have a password (set it in Imager); without one, cron keeps full passwordless sudo until
# `sudo passwd <user> && sudo bash ~/bin/nepenthes/pi-setup/limit-sudo.sh` is run by hand.
if ! bash "$P/pi-setup/limit-sudo.sh" "$U"; then
  echo "WARNING: passwordless sudo NOT limited; see the comment above limit-sudo.sh in firstboot.sh"
  echo "$U ALL=(ALL) NOPASSWD:ALL" >/etc/sudoers.d/010-$U-nopasswd
  chmod 440 /etc/sudoers.d/010-$U-nopasswd
  visudo -cf /etc/sudoers.d/010-$U-nopasswd
fi

# No IPv6 on wlan0: the kernel takes a public address from the router's adverts even though
# NetworkManager ignores IPv6, and sshd would listen on it. The Pi needs only IPv4.
bash "$P/pi-setup/disable-ipv6.sh" || echo "WARNING: IPv6 NOT turned off; run sudo bash ~/bin/nepenthes/pi-setup/disable-ipv6.sh"

# Root's own bluepy-helper, no rpcbind, and a boot partition only root can read
bash "$P/pi-setup/harden-pi.sh" "$U" || echo "WARNING: NOT hardened; run sudo bash ~/bin/nepenthes/pi-setup/harden-pi.sh"

# Services this Pi doesn't need
bash "$P/pi-setup/trim-services.sh" || echo "WARNING: services NOT trimmed; run sudo bash ~/bin/nepenthes/pi-setup/trim-services.sh"

# Fresh heartbeat so the first healthcheck runs give nepenthes a few minutes before judging it stale
as_user "echo '{\"timestamp\": \"'\$(date +%Y-%m-%dT%H:%M:%S.%6N)'\"}' > $P/data/heartbeat.json"

# Cron takes over from here: healthcheck starts nepenthes in tmux within a minute
as_user 'crontab -' <<EOF
PATH=$H/.local/bin:/usr/local/bin:/usr/bin:/bin
UV_NO_DEV=1
UV_NO_SYNC=1
* * * * * cd ~/bin/nepenthes && uv run healthcheck.py || logger -t nepenthes-cron "healthcheck.py failed (\$?)"
*/30 * * * * cd ~/bin/nepenthes && uv run auto_update.py || logger -t nepenthes-cron "auto_update.py failed (\$?)"
EOF

# Secrets no longer needed on the FAT boot partition
rm -rf "$S"
echo "NEPENTHES SETUP DONE"
date
