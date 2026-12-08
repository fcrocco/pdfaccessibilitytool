#!/usr/bin/env bash
# Install the pilot directly on Ubuntu 22.04/24.04 (no Docker), run as a systemd service on port 8000.
# Usage: sudo bash deploy/setup-ubuntu.sh            (run from the repository folder)
set -euo pipefail
APP_DIR=/opt/pdfa11y
DATA_DIR=/var/lib/pdfa11y
SRC="$(cd "$(dirname "$0")/.." && pwd)"

echo "== Installing system packages"
apt-get update
apt-get install -y python3 python3-venv python3-pip tesseract-ocr tesseract-ocr-eng \
  fonts-dejavu fonts-liberation fonts-noto-core libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
  nodejs npm curl rsync
# Chromium for the accessibility check: Ubuntu ships it as a snap; Google Chrome works too.
if ! command -v chromium >/dev/null && ! command -v chromium-browser >/dev/null && ! command -v google-chrome >/dev/null; then
  snap install chromium || echo "!! Install Chromium or Google Chrome, then set CHROME in /etc/pdfa11y.env"
fi
CHROME_BIN="$(command -v google-chrome || command -v chromium || command -v chromium-browser || echo /snap/bin/chromium)"

echo "== Creating the service user and folders"
id pdfa11y >/dev/null 2>&1 || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin pdfa11y
mkdir -p "$APP_DIR" "$DATA_DIR"
rsync -a --delete --exclude .git --exclude data --exclude node_modules "$SRC"/ "$APP_DIR"/
chown -R pdfa11y:pdfa11y "$APP_DIR" "$DATA_DIR"

echo "== Installing Python and Node packages"
sudo -u pdfa11y python3 -m venv "$APP_DIR/.venv"
sudo -u pdfa11y "$APP_DIR/.venv/bin/pip" install --upgrade pip
sudo -u pdfa11y "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"
(cd "$APP_DIR/tools" && sudo -u pdfa11y npm install --omit=dev --no-audit --no-fund)

if [ ! -f /etc/pdfa11y.env ]; then
  sed -e "s#^DATA_DIR=.*#DATA_DIR=$DATA_DIR#" -e "s#^CHROME=.*#CHROME=$CHROME_BIN#" "$APP_DIR/.env.example" > /etc/pdfa11y.env
  chmod 640 /etc/pdfa11y.env && chown root:pdfa11y /etc/pdfa11y.env
fi

echo "== Installing the systemd service"
cp "$APP_DIR/deploy/pdfa11y.service" /etc/systemd/system/pdfa11y.service
systemctl daemon-reload
systemctl enable --now pdfa11y
sleep 3
curl -fsS http://127.0.0.1:8000/healthz && echo && echo "== Done. The app is running on http://127.0.0.1:8000 (settings: /etc/pdfa11y.env)"
