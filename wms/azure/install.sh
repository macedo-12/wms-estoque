#!/usr/bin/env bash
# Instala ou ATUALIZA o WMS em Ubuntu 22.04/24.04 (VM do Azure).
# Uso:  sudo bash azure/install.sh https wms.suaempresa.com    (recomendado: Caddy + HTTPS)
#       sudo bash azure/install.sh http                         (sem HTTPS, porta 8080 direto)
# Opcional (variaveis antes do comando):
#   WMS_TZ=America/Sao_Paulo        fuso horario da VM (padrao: America/Sao_Paulo; a VM vem em UTC)
#   WMS_BACKUP_COPY=/mnt/wmsbackup  2o destino do backup diario (ex.: Azure Files montado)
#   ex.: sudo WMS_BACKUP_COPY=/mnt/wmsbackup bash azure/install.sh https wms.suaempresa.com
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Execute com sudo."; exit 1; }
MODE="${1:-https}"; DOMAIN="${2:-}"
TZ_NAME="${WMS_TZ:-America/Sao_Paulo}"
BACKUP_COPY="${WMS_BACKUP_COPY:-}"
if [ "$MODE" != "http" ] && [ "$MODE" != "https" ]; then
  echo "Modo inválido: use 'https' ou 'http'."
  exit 1
fi
if [ "$MODE" = "https" ]; then
  if [ -z "$DOMAIN" ] || ! [[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]]; then
    echo "Informe um domínio válido: sudo bash azure/install.sh https wms.suaempresa.com"
    exit 1
  fi
fi
if [ -n "$BACKUP_COPY" ] && ! [[ "$BACKUP_COPY" =~ ^/[A-Za-z0-9._/-]+$ ]]; then
  echo "WMS_BACKUP_COPY deve ser um caminho absoluto simples (ex.: /mnt/wmsbackup)."
  exit 1
fi

SRC="$(cd "$(dirname "$0")/.." && pwd)"
apt-get update -y && apt-get install -y python3 rsync
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || { echo "Requer Python 3.9+."; exit 1; }

# Fuso horario: a VM do Azure vem em UTC. Sem isto, o CSV exportado e os nomes dos backups ficam
# 3 h adiantados e o backup "das 18:15" roda as 15:15 de Brasilia.
timedatectl set-timezone "$TZ_NAME"
systemctl restart cron 2>/dev/null || true

id wms >/dev/null 2>&1 || useradd --system --home /opt/wms --shell /usr/sbin/nologin wms
mkdir -p /opt/wms /var/lib/wms/backups
# Copia so o necessario: nada de banco/backup/log locais, segredos ou scripts do Windows.
rsync -a --delete \
  --exclude 'wms.db*' --exclude '*.db' --exclude backups --exclude logs --exclude azure --exclude __pycache__ \
  --exclude 'senha-inicial-admin.txt' --exclude 'python-path.txt' --exclude 'backup-destino.txt' \
  --exclude '*.bat' --exclude '*.ps1' --exclude '.git*' \
  "$SRC"/ /opt/wms/
chown -R root:root /opt/wms
chown -R wms:wms /var/lib/wms
chmod 700 /var/lib/wms /var/lib/wms/backups
if [ -n "$BACKUP_COPY" ]; then
  mkdir -p "$BACKUP_COPY"
  chown wms:wms "$BACKUP_COPY" 2>/dev/null || true   # em Azure Files (CIFS) o dono vem das opcoes de montagem
  sudo -u wms test -w "$BACKUP_COPY" || echo "AVISO: o usuario wms nao consegue gravar em $BACKUP_COPY (ver uid/gid da montagem)."
fi

if [ "$MODE" = "https" ]; then HOST=127.0.0.1; SEC=1; else HOST=0.0.0.0; SEC=0; fi
cat > /etc/systemd/system/wms.service <<EOF
[Unit]
Description=WMS Estoque
After=network.target
[Service]
User=wms
UMask=0077
WorkingDirectory=/opt/wms
Environment=WMS_DB=/var/lib/wms/wms.db
Environment=WMS_HOST=$HOST
Environment=WMS_PORT=8080
Environment=WMS_HTTPS=$SEC
Environment=WMS_TRUST_PROXY=$SEC
Environment=TZ=$TZ_NAME
ExecStart=/usr/bin/python3 -u /opt/wms/server.py
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/wms
[Install]
WantedBy=multi-user.target
EOF

COPYVAR=""
[ -n "$BACKUP_COPY" ] && COPYVAR="WMS_BACKUP_COPY=$BACKUP_COPY "
# backup.py registra sucesso/erro em /var/lib/wms/backups/backup.log
echo "15 18 * * * wms TZ=$TZ_NAME WMS_DB=/var/lib/wms/wms.db WMS_BACKUP_DIR=/var/lib/wms/backups ${COPYVAR}/usr/bin/python3 /opt/wms/backup.py >/dev/null 2>&1" > /etc/cron.d/wms-backup
chmod 644 /etc/cron.d/wms-backup
systemctl daemon-reload
systemctl enable wms
systemctl restart wms   # restart (e nao so "start"): ao ATUALIZAR, garante que a versao nova entre no ar
sleep 2
systemctl is-active --quiet wms || { echo "ERRO: o servico wms nao subiu. Veja: journalctl -u wms -n 50"; exit 1; }

if [ "$MODE" = "https" ]; then
  if ! command -v caddy >/dev/null 2>&1; then
    # Ubuntu 22.04 nao tem o pacote caddy nos repositorios padrao: usa o repositorio oficial do Caddy.
    if ! apt-get install -y caddy; then
      apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl gnupg
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
      apt-get update -y
      apt-get install -y caddy
    fi
  fi
  # Nao sobrescreve um Caddyfile ja configurado pela TI (ex.: certificado da CA da empresa).
  if [ -f /etc/caddy/Caddyfile ] && grep -q '127.0.0.1:8080' /etc/caddy/Caddyfile; then
    echo "Caddyfile existente mantido (/etc/caddy/Caddyfile)."
  else
    sed "s|wms\.suaempresa\.com|$DOMAIN|g" "$SRC/azure/Caddyfile.example" > /etc/caddy/Caddyfile
  fi
  systemctl enable caddy >/dev/null 2>&1 || true
  systemctl restart caddy
fi

echo
echo "=== WMS instalado ($MODE) | fuso: $TZ_NAME ==="
# A senha inicial NAO vai para o journal: o servidor grava num arquivo so-leitura do usuario wms,
# apagado automaticamente quando o admin troca a senha.
PWFILE=/var/lib/wms/senha-inicial-admin.txt
for _ in $(seq 1 10); do [ -f "$PWFILE" ] && break; sleep 1; done
if [ -f "$PWFILE" ]; then
  cat "$PWFILE"
  echo "Obs.: Na 1a entrada o sistema exigira a troca imediata da senha do admin."
  echo "Rever depois (enquanto nao trocada): sudo cat $PWFILE"
else
  echo "Senha inicial nao encontrada: o admin ja foi criado antes (banco existente) ou a senha ja foi trocada."
fi
if [ -z "$BACKUP_COPY" ]; then echo "AVISO: backups so neste disco. Ative o Azure Backup da VM ou use WMS_BACKUP_COPY."; fi
if [ "$MODE" = "https" ]; then echo "Acesse: https://$DOMAIN"; else echo "Acesse: http://IP-PRIVADO-DA-VM:8080"; fi
