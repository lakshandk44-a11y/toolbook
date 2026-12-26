#!/bin/bash
# VPS (Ubuntu/Debian):  sudo bash install.sh YOUR_PIN
set -e
[ -n "$1" ] || { echo "PIN එකක් දෙන්න: sudo bash install.sh 5821"; exit 1; }
[ "$(pwd)" = /opt/toolbook ] || { echo "/opt/toolbook ඇතුළේ run කරන්න"; exit 1; }
apt-get update && apt-get install -y python3-openpyxl git
echo "PIN=$1" > /etc/toolbook.env; chmod 600 /etc/toolbook.env
cat > /etc/systemd/system/toolbook.service <<U
[Unit]
Description=Tool Book
After=network.target
[Service]
ExecStart=/usr/bin/python3 /opt/toolbook/app.py
EnvironmentFile=/etc/toolbook.env
DynamicUser=yes
StateDirectory=toolbook
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
U
echo "* * * * * root git -C /opt/toolbook pull --ff-only -q" > /etc/cron.d/toolbook
systemctl daemon-reload; systemctl enable toolbook; systemctl restart toolbook
sleep 5; systemctl --no-pager status toolbook
