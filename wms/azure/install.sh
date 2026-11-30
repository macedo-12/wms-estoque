#!/usr/bin/env bash
# Instala o WMS em Ubuntu 22.04/24.04 (VM do Azure).
# Uso:  sudo bash azure/install.sh https wms.suaempresa.com    (recomendado: Caddy + HTTPS)
#       sudo bash azure/install.sh http                         (sem HTTPS, porta 8080 direto)
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Execute com sudo."; exit 1; }
MODE="${1:-https}"; DOMAIN="${2:-}"
[ "$MODE" = "http" ] || [ -n "$DOMAIN" ] || { echo "Informe o nome do servidor: sudo bash azure/install.sh https wms.suaempresa.com"; exit 1; }
SRC="$(cd "$(dirname "$0")/.." && pwd)"
apt-get update -y && apt-get install -y python3 rsync
id wms >/dev/null 2>&1 || useradd --system --home /opt/wms --shell /usr/sbin/nologin wms
mkdir -p /opt/wms /var/lib/wms/backups
rsync -a --delete --exclude 'wms.db*' --exclude backups --exclude azure --exclude __pycache__ "$SRC"/ /opt/wms/
chown -R root:root /opt/wms; chown -R wms:wms /var/lib/wms; chmod 700 /var/lib/wms
if [ "$MODE" = "https" ]; then HOST=127.0.0.1; SEC=1; else HOST=0.0.0.0; SEC=0; fi
cat > /etc/systemd/system/wms.service <<EOF
[Unit]
Description=WMS Estoque
After=network.target
[Service]
User=wms
WorkingDirectory=/opt/wms
Environment=WMS_DB=/var/lib/wms/wms.db
Environment=WMS_HOST=$HOST
Environment=WMS_PORT=8080
Environment=WMS_HTTPS=$SEC
Environment=WMS_TRUST_PROXY=$SEC
ExecStart=/usr/bin/python3 /opt/wms/server.py
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/var/lib/wms
[Install]
WantedBy=multi-user.target
EOF
echo '15 18 * * * wms WMS_DB=/var/lib/wms/wms.db WMS_BACKUP_DIR=/var/lib/wms/backups /usr/bin/python3 /opt/wms/backup.py >/dev/null 2>&1' > /etc/cron.d/wms-backup
systemctl daemon-reload; systemctl enable --now wms; sleep 2
if [ "$MODE" = "https" ]; then
  apt-get install -y caddy
  sed "s/wms.suaempresa.com/$DOMAIN/" "$SRC/azure/Caddyfile.example" > /etc/caddy/Caddyfile
  systemctl restart caddy
fi
echo; echo "=== WMS instalado ($MODE) ==="
journalctl -u wms --no-pager | grep -A1 "Usuário inicial" | tail -2 || true
echo "Se a senha acima nao aparecer (ja existia banco), o admin ja foi criado antes."
[ "$MODE" = "https" ] && echo "Acesse: https://$DOMAIN" || echo "Acesse: http://IP-PRIVADO-DA-VM:8080"
