#!/usr/bin/env bash
# Sets up a public node on Ubuntu 22.04 or 24.04.
# Run it from the unzipped release folder.
#   A server you use for other things:  sudo bash setup-server.sh
#   A fresh, rented server:             sudo bash setup-server.sh --firewall
# --firewall blocks every incoming port except SSH and the node. Without it, the
# script never turns a firewall on or changes what your other services can do.
# To update later, unzip the new release and run it again.
set -euo pipefail

PORT=9444
FIREWALL=no
case "${1:-}" in
  "") ;;
  --firewall) FIREWALL=yes ;;
  *) echo "Unknown option: $1"; exit 1 ;;
esac
SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

[ "$(id -u)" -eq 0 ] || { echo "Please run this with sudo."; exit 1; }
command -v apt-get >/dev/null || { echo "This script is for Ubuntu or Debian."; exit 1; }
for file in starlingcoin.py mining.py stratum.py network.json seeds.txt wordlist.txt; do
  [ -f "$SOURCE/$file" ] || { echo "Missing $file. Run this from the unzipped release."; exit 1; }
done

echo "Installing what it needs..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q python3 python3-cryptography
if [ "$FIREWALL" = yes ]; then apt-get install -y -q ufw unattended-upgrades; fi

echo "Installing the node..."
id starlingcoin >/dev/null 2>&1 || useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin starlingcoin
install -d -o root -g root -m 755 /opt/starlingcoin
for file in starlingcoin.py mining.py stratum.py network.json seeds.txt wordlist.txt; do
  install -o root -g root -m 644 "$SOURCE/$file" "/opt/starlingcoin/$file"
done

cat > /etc/systemd/system/starlingcoin.service <<UNIT
[Unit]
Description=Starling Coin test network node
After=network-online.target
Wants=network-online.target

[Service]
User=starlingcoin
ExecStart=/usr/bin/python3 /opt/starlingcoin/starlingcoin.py --server --p2p-port $PORT --data /var/lib/starlingcoin
KillSignal=SIGINT
Restart=always
RestartSec=5
StateDirectory=starlingcoin
StateDirectoryMode=0700
MemoryMax=80%
TasksMax=300
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
PrivateDevices=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=true
LockPersonality=true
MemoryDenyWriteExecute=true
CapabilityBoundingSet=
SystemCallArchitectures=native
UMask=0077

[Install]
WantedBy=multi-user.target
UNIT

if [ "$FIREWALL" = yes ]; then
  echo "Setting up the firewall..."
  # Keep every SSH port open, so this can't lock you out.
  ssh_ports="$( (sshd -T 2>/dev/null || true) | awk '$1 == "port" {print $2}')"
  current="$(echo "${SSH_CONNECTION:-}" | awk '{print $4}')"
  for p in ${ssh_ports:-22} $current; do ufw allow "$p/tcp"; done
  ufw allow "$PORT/tcp"
  ufw default deny incoming
  ufw --force enable
elif command -v ufw >/dev/null && [[ "$(LC_ALL=C ufw status)" == "Status: active"* ]]; then
  echo "Your firewall is already on, so opening port $PORT in it..."
  ufw allow "$PORT/tcp"
else
  echo "Leaving your firewall settings alone."
fi

if systemctl cat sterling.service >/dev/null 2>&1; then
  echo "Stopping the old Sterling node, which used the same port. Its files are kept."
  systemctl disable --now sterling
fi

systemctl daemon-reload
systemctl enable starlingcoin
systemctl restart starlingcoin
sleep 3
systemctl --no-pager --lines=5 status starlingcoin
echo
echo "Done. Check it from your own computer by opening:  http://YOUR-SERVER-IP:$PORT/p2p/info"
echo "Watch the log with:  journalctl -u starlingcoin -f"
