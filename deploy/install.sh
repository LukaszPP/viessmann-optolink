#!/usr/bin/env bash
# Run on the Raspberry Pi from the repository root: sudo bash deploy/install.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
apt-get update
apt-get install -y python3-serial python3-paho-mqtt
id optolink >/dev/null 2>&1 || \
  useradd --system --no-create-home --shell /usr/sbin/nologin --groups dialout optolink
install -d /opt/optolink
install -m 0644 scripts/optolink_mqtt.py /opt/optolink/optolink_mqtt.py
[ -f /etc/optolink.env ] || install -m 0640 -o root -g optolink deploy/optolink.env.example /etc/optolink.env
install -m 0644 deploy/optolink.service /etc/systemd/system/optolink.service
systemctl daemon-reload
echo "Now edit /etc/optolink.env, then run: sudo systemctl enable --now optolink"
echo "Logs: journalctl -u optolink -f"
