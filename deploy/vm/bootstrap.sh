#!/usr/bin/env bash
# VM bootstrap and hardening (DEPLOYMENT.md 4, 16; runbook R-01): run once as root on a fresh
# Debian 12/13 or Ubuntu 24.04 VM from the provider's minimal image.
#
#   deploy/vm/bootstrap.sh <app|ops|staging> <private ip> <private cidr> <deploy ssh public key>
#
# Firewall default deny; only the ports of DEPLOYMENT.md 4 for the role ("private": from the
# private network only; "public": from anywhere). SSH keys only, on the private interface,
# no root login; automatic security updates; fail2ban; Docker Engine; the deploy user; the
# directories the stack expects. Idempotent.
set -euo pipefail

ROLE=${1:?role: app, ops or staging}
PRIVATE_IP=${2:?private ip}
PRIVATE_CIDR=${3:?private network, e.g. 10.0.0.0/16}
DEPLOY_KEY=${4:?deploy user ssh public key}

case "$ROLE" in
  app) PORTS=("8000/tcp private" "8080/tcp private" "7800/tcp private" "57800/tcp private" "9000/tcp private" "9100/tcp private" "9101/tcp private" "22/tcp private") ;;
  ops) PORTS=("51820/udp public" "3000/tcp private" "3100/tcp private" "3001/tcp private" "9101/tcp private" "22/tcp private") ;;
  staging) PORTS=("80/tcp public" "443/tcp public" "51820/udp public" "3000/tcp private" "3100/tcp private" "3001/tcp private" "22/tcp private") ;;
  *) echo "unknown role $ROLE" >&2; exit 2 ;;
esac

export DEBIAN_FRONTEND=noninteractive

# --- packages and automatic security updates ----------------------------------------------
apt-get update -q
apt-get upgrade -y -q
apt-get install -y -q ca-certificates curl gnupg ufw fail2ban unattended-upgrades rsync \
  wireguard-tools age
dpkg-reconfigure -f noninteractive unattended-upgrades
cat >/etc/apt/apt.conf.d/20auto-upgrades <<'CONF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
CONF

# --- Docker Engine (official repository) --------------------------------------------------
# shellcheck source=/dev/null
. /etc/os-release
install -m 0755 -d /etc/apt/keyrings
curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
echo "deb [signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$ID $VERSION_CODENAME stable" \
  >/etc/apt/sources.list.d/docker.list
apt-get update -q
apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-compose-plugin
cat >/etc/docker/daemon.json <<'CONF'
{"log-driver": "json-file", "log-opts": {"max-size": "20m", "max-file": "5"},
 "live-restore": true, "no-new-privileges": true}
CONF
systemctl restart docker
# Docker-published ports bypass ufw: the compose files bind every private port to the VM's
# private address (checked by T-D-03), so only Caddy's 80/443 on staging are public.

# --- deploy user --------------------------------------------------------------------------
id deploy >/dev/null 2>&1 || useradd --create-home --shell /bin/bash deploy
usermod -aG docker deploy
install -d -m 0700 -o deploy -g deploy /home/deploy/.ssh
echo "$DEPLOY_KEY" >/home/deploy/.ssh/authorized_keys
chown deploy:deploy /home/deploy/.ssh/authorized_keys
chmod 0600 /home/deploy/.ssh/authorized_keys
install -d -m 0755 -o deploy -g deploy /opt/appointments
# /run is tmpfs: decrypted env files never touch the disk (DEPLOYMENT.md 6.3).
cat >/etc/tmpfiles.d/appointments.conf <<'CONF'
d /run/appointments 0700 deploy deploy -
CONF
systemd-tmpfiles --create /etc/tmpfiles.d/appointments.conf
# node-exporter's textfile collector; the backup job writes as uid 70.
install -d -m 0775 -o 70 -g deploy /var/lib/node_exporter/textfile

# --- SSH: keys only, private interface, no root -------------------------------------------
cat >/etc/ssh/sshd_config.d/10-appointments.conf <<CONF
ListenAddress $PRIVATE_IP
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers deploy
CONF
sshd -t
systemctl restart ssh

# --- firewall: default deny, DEPLOYMENT.md 4 only ------------------------------------------
ufw --force reset
ufw default deny incoming
ufw default allow outgoing
for rule in "${PORTS[@]}"; do
  read -r port scope <<<"$rule"
  if [[ "$scope" == public ]]; then
    ufw allow "$port"
  else
    ufw allow from "$PRIVATE_CIDR" to any port "${port%/*}" proto "${port#*/}"
  fi
done
ufw --force enable

# --- fail2ban for sshd --------------------------------------------------------------------
cat >/etc/fail2ban/jail.d/sshd.local <<'CONF'
[sshd]
enabled = true
maxretry = 5
bantime = 1h
CONF
systemctl enable --now fail2ban
systemctl restart fail2ban

echo "bootstrap of $ROLE VM done"
