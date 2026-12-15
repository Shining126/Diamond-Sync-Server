#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# Diamond Sync Server — Installer Automatico Linux (Debian/Ubuntu/Raspberry Pi)
# Uso: curl -fsSL https://raw.githubusercontent.com/Shining126/Diamond-Sync-Server/main/packaging/linux/install.sh | sudo bash
# =============================================================================

REPO_URL="${DIAMOND_REPO_URL:-https://github.com/Shining126/Diamond-Sync-Server.git}"
INSTALL_DIR="/opt/diamond-sync-server"
SERVICE_USER="diamondsync"
SERVICE_FILE="/etc/systemd/system/diamond-sync.service"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Esegui questo script con sudo (es: sudo bash install.sh)"
  exit 1
fi

echo "==> 1/5 Verifica e installazione dipendenze di sistema (python3, venv, git)..."
if command -v apt-get >/dev/null 2>&1; then
  apt-get update -y
  apt-get install -y python3 python3-venv python3-pip git curl
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y python3 python3-pip git curl
elif command -v pacman >/dev/null 2>&1; then
  pacman -Sy --noconfirm python python-pip git curl
else
  echo "Package manager non riconosciuto: assicurati che python3, venv e git siano installati."
fi

echo "==> 2/5 Creazione utente di sistema '${SERVICE_USER}'..."
if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --home-dir "${INSTALL_DIR}" --shell /usr/sbin/nologin "${SERVICE_USER}"
fi

echo "==> 3/5 Download / aggiornamento codice in ${INSTALL_DIR}..."
if [[ -d "${INSTALL_DIR}/.git" ]]; then
  git -C "${INSTALL_DIR}" fetch --tags
  git -C "${INSTALL_DIR}" pull --ff-only
else
  git clone "${REPO_URL}" "${INSTALL_DIR}"
fi

echo "==> 4/5 Creazione virtualenv Python e installazione librerie..."
python3 -m venv "${INSTALL_DIR}/.venv"
"${INSTALL_DIR}/.venv/bin/pip" install --upgrade pip
"${INSTALL_DIR}/.venv/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"

if [[ ! -f "${INSTALL_DIR}/config.toml" ]]; then
  cp "${INSTALL_DIR}/example/config.example.toml" "${INSTALL_DIR}/config.toml"
  # Genera automaticamente segreti sicuri e password admin casuale alla prima installazione
  ADMIN_PW=$(python3 -c "import secrets; print('Dmd-' + secrets.token_urlsafe(12))")
  JWT_SEC=$(python3 -c "import secrets; print(secrets.token_hex(32))")
  ENC_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")
  SESS_SEC=$(python3 -c "import secrets; print(secrets.token_hex(32))")
  sed -i "s|CHANGE_ME_STRONG_PASSWORD|${ADMIN_PW}|g" "${INSTALL_DIR}/config.toml"
  sed -i "s|CHANGE_ME_RANDOM_HEX_64|${JWT_SEC}|g" "${INSTALL_DIR}/config.toml"
  sed -i "s|CHANGE_ME_RANDOM_ENCRYPTION_KEY|${ENC_KEY}|g" "${INSTALL_DIR}/config.toml"
  sed -i "s|CHANGE_ME_RANDOM_SESSION_KEY|${SESS_SEC}|g" "${INSTALL_DIR}/config.toml"
  echo ""
  echo "================================================================="
  echo "  PRIMA INSTALLAZIONE COMPLETATA!"
  echo "  Admin username: admin"
  echo "  Admin password: ${ADMIN_PW}"
  echo "  Configurazione: ${INSTALL_DIR}/config.toml"
  echo "================================================================="
  echo ""
fi

mkdir -p "${INSTALL_DIR}/data/backups" "${INSTALL_DIR}/logs"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${INSTALL_DIR}"
chmod 600 "${INSTALL_DIR}/config.toml"

echo "==> 5/5 Configurazione e avvio servizio systemd..."
cat > "${SERVICE_FILE}" <<EOF
[Unit]
Description=Diamond Sync Server (NamaStefano Backend)
After=network.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${INSTALL_DIR}
ExecStart=${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/run.py --mode production
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now diamond-sync.service
systemctl status diamond-sync.service --no-pager || true
echo "==> Pronto! Verifica: curl http://127.0.0.1:8000/api/v1/health"
