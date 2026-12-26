#!/usr/bin/env bash
# Media Explorer Downloader — nginx + HTTPS setup
# Usage: curl -fsSL https://raw.githubusercontent.com/Its2Pawan/its2pawan-downloader/main/setup-domain.sh | sudo bash -s -- api.your-domain.com
set -euo pipefail

DOMAIN="${1:-}"
if [ -z "$DOMAIN" ]; then
  echo "Usage: setup-domain.sh api.your-domain.com"
  echo "First point the domain DNS A record to this VPS IP."
  exit 1
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root/sudo."
  exit 1
fi

echo "==> Installing nginx + certbot for $DOMAIN"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y nginx certbot python3-certbot-nginx

cat > /etc/nginx/sites-available/its2pawan-downloader <<EOF
server {
    listen 80;
    server_name $DOMAIN;
    client_max_body_size 10m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
        proxy_buffering off;
    }
}
EOF

ln -sf /etc/nginx/sites-available/its2pawan-downloader /etc/nginx/sites-enabled/its2pawan-downloader
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

echo "==> Getting HTTPS certificate..."
certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos --register-unsafely-without-email --redirect

echo "==> Health check https://$DOMAIN/api/health"
curl -fsS "https://$DOMAIN/api/health"
echo ""
echo "Done. Set site apiBase to https://$DOMAIN/api"
