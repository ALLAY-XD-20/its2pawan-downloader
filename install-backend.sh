#!/usr/bin/env bash
# Its2Pawan Downloader — one-line VPS backend install
# Usage: curl -fsSL https://raw.githubusercontent.com/Its2Pawan/its2pawan-downloader/main/install-backend.sh | bash
set -euo pipefail

REPO_RAW="https://raw.githubusercontent.com/Its2Pawan/its2pawan-downloader/main"
INSTALL_DIR="${INSTALL_DIR:-/opt/its2pawan-downloader}"
PORT="${PORT:-8000}"

echo "==> Its2Pawan Downloader backend install"
echo "    Directory: $INSTALL_DIR"
echo "    Port: $PORT"

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run as root (or with sudo):"
  echo "  curl -fsSL $REPO_RAW/install-backend.sh | sudo bash"
  exit 1
fi

echo "==> Installing system packages (ffmpeg, python3, venv)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ffmpeg python3 python3-venv python3-pip curl ca-certificates

echo "==> Downloading backend.py..."
mkdir -p "$INSTALL_DIR/downloads"
curl -fsSL "$REPO_RAW/backend.py" -o "$INSTALL_DIR/backend.py"
curl -fsSL "$REPO_RAW/requirements-backend.txt" -o "$INSTALL_DIR/requirements-backend.txt"

echo "==> Creating Python venv and installing dependencies..."
python3 -m venv "$INSTALL_DIR/venv"
"$INSTALL_DIR/venv/bin/pip" install --upgrade pip
"$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements-backend.txt"

if [ ! -f "$INSTALL_DIR/.env" ]; then
  cat > "$INSTALL_DIR/.env" <<EOF
HOST=127.0.0.1
PORT=$PORT
DOWNLOAD_DIR=$INSTALL_DIR/downloads
CORS_ORIGINS=https://its2pawan-downloader.vercel.app
EOF
  echo "==> Created $INSTALL_DIR/.env"
fi

echo "==> Creating systemd service..."
cat > /etc/systemd/system/its2pawan-downloader.service <<EOF
[Unit]
Description=Its2Pawan Downloader backend
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
EnvironmentFile=$INSTALL_DIR/.env
ExecStart=$INSTALL_DIR/venv/bin/python $INSTALL_DIR/backend.py
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable its2pawan-downloader
systemctl restart its2pawan-downloader

echo "==> Waiting for health check..."
for i in $(seq 1 15); do
  if curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
    echo ""
    curl -fsS "http://127.0.0.1:$PORT/api/health"
    echo ""
    echo "==> Done. Backend is running on http://127.0.0.1:$PORT"
    echo "    Health:  http://127.0.0.1:$PORT/api/health"
    echo "    Docs:    http://127.0.0.1:$PORT/api/docs"
    echo "    Logs:    journalctl -u its2pawan-downloader -f"
    echo ""
    echo "Next: point a domain (api.your-domain.com) to this VPS, put nginx + HTTPS"
    echo "in front of port $PORT (guide in README), then set the site apiBase to"
    echo "https://api.your-domain.com/api"
    exit 0
  fi
  sleep 2
done

echo "Backend did not answer health check. Check logs:"
echo "  journalctl -u its2pawan-downloader -n 100 --no-pager"
exit 1
