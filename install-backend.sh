#!/usr/bin/env bash
# Media Explorer Downloader — one-line VPS backend install
# Usage (install or fix/update an existing install, idempotent):
#   curl -fsSL "https://raw.githubusercontent.com/Its2Pawan/its2pawan-downloader/main/install-backend.sh?v=2" | sudo bash
set -euo pipefail

REPO_RAW="https://raw.githubusercontent.com/Its2Pawan/its2pawan-downloader/main"
INSTALL_DIR="${INSTALL_DIR:-/opt/its2pawan-downloader}"
PORT="${PORT:-8000}"

echo "==> Media Explorer Downloader backend install"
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

# Idempotent .env fix: create if missing, otherwise update keys in place
# (keeps any other settings such as BACKEND_API_KEY untouched).
touch "$INSTALL_DIR/.env"
set_env() {
  key="$1"; value="$2"
  if grep -q "^${key}=" "$INSTALL_DIR/.env"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "$INSTALL_DIR/.env"
  else
    echo "${key}=${value}" >> "$INSTALL_DIR/.env"
  fi
}
set_env HOST 0.0.0.0
set_env PORT "$PORT"
set_env DOWNLOAD_DIR "$INSTALL_DIR/downloads"
set_env CORS_ORIGINS "https://its2pawan-downloader.vercel.app"
set_env FILE_EXPIRY_HOURS 48
# Proxy rotation stays OFF unless the operator opts in (untrusted public
# proxies). Preserve an existing choice across re-runs of this installer.
grep -q "^USE_PROXY_ROTATION=" "$INSTALL_DIR/.env" || echo "USE_PROXY_ROTATION=0" >> "$INSTALL_DIR/.env"
grep -q "^PROXY_MAX_RETRIES=" "$INSTALL_DIR/.env" || echo "PROXY_MAX_RETRIES=3" >> "$INSTALL_DIR/.env"
echo "==> Proxy rotation: $(grep '^USE_PROXY_ROTATION=' "$INSTALL_DIR/.env") (set USE_PROXY_ROTATION=1 in $INSTALL_DIR/.env + restart to enable blocked-IP proxy retry)"
echo "==> .env ready (HOST=0.0.0.0 PORT=$PORT FILE_EXPIRY_HOURS=48 auto-cleaner)"

if command -v ufw >/dev/null 2>&1; then
  echo "==> Allowing $PORT/tcp in ufw..."
  ufw allow "$PORT/tcp" || true
fi

echo "==> Creating systemd service..."
cat > /etc/systemd/system/its2pawan-downloader.service <<EOF
[Unit]
Description=Media Explorer Downloader backend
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
    PUBLIC_IP="$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')"
    echo "==> Done. Backend is running on 0.0.0.0:$PORT (public IP: $PUBLIC_IP)"
    echo "    Health:  http://$PUBLIC_IP:$PORT/api/health"
    echo "    Docs:    http://$PUBLIC_IP:$PORT/api/docs"
    echo "    Logs:    journalctl -u its2pawan-downloader -f"
    echo "    Downloaded files auto-delete after 48 hours."
    echo ""
    echo "No domain needed: the Vercel site proxies /api to this IP server-side."
    echo "Optional later: domain + nginx + HTTPS (guide in README)."
    exit 0
  fi
  sleep 2
done

echo "Backend did not answer health check. Check logs:"
echo "  journalctl -u its2pawan-downloader -n 100 --no-pager"
exit 1
