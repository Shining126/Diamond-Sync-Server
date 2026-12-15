#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# Costruisce il pacchetto Debian/Ubuntu: diamond-sync-server_<version>_all.deb
# Uso: bash packaging/linux/build_deb.sh 1.0.0
# =============================================================================

VERSION="${1:-1.0.0}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PKG_NAME="diamond-sync-server"
BUILD_DIR="${ROOT_DIR}/dist/deb_staging/${PKG_NAME}_${VERSION}_all"
OUT_DEB="${ROOT_DIR}/dist/${PKG_NAME}_${VERSION}_all.deb"

rm -rf "${BUILD_DIR}"
mkdir -p \
  "${BUILD_DIR}/DEBIAN" \
  "${BUILD_DIR}/opt/diamond-sync-server" \
  "${BUILD_DIR}/etc/diamond-sync" \
  "${BUILD_DIR}/lib/systemd/system"

# Copia codice sorgente dell'app
cp -r "${ROOT_DIR}/app" "${BUILD_DIR}/opt/diamond-sync-server/"
cp "${ROOT_DIR}/run.py" "${ROOT_DIR}/requirements.txt" "${ROOT_DIR}/README.md" "${BUILD_DIR}/opt/diamond-sync-server/"
cp "${ROOT_DIR}/example/config.example.toml" "${BUILD_DIR}/etc/diamond-sync/config.toml"

# Pulisce eventuali __pycache__
find "${BUILD_DIR}" -type d -name "__pycache__" -exec rm -rf {} +

# File di controllo Debian
cat > "${BUILD_DIR}/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: web
Priority: optional
Architecture: all
Depends: python3 (>= 3.11), python3-venv, python3-pip
Maintainer: Shining126 <https://github.com/Shining126/Diamond-Sync-Server>
Description: Diamond Sync Server - Backend Python per NamaStefano (Diamond Stock IA)
 Server web leggero e personalizzabile con API REST /api/v1/*, sincronizzazione
 inventario SQLite, Avatar Sync PNG 256x256, Portale Utente e Dashboard Admin.
EOF

# Preserva la configurazione durante futuri aggiornamenti del .deb
cat > "${BUILD_DIR}/DEBIAN/conffiles" <<EOF
/etc/diamond-sync/config.toml
EOF

# Servizio systemd
cat > "${BUILD_DIR}/lib/systemd/system/diamond-sync.service" <<EOF
[Unit]
Description=Diamond Sync Server (NamaStefano Backend)
After=network.target

[Service]
Type=simple
User=diamondsync
Group=diamondsync
Environment=DIAMOND_HOME=/var/lib/diamond-sync
Environment=DIAMOND_CONFIG=/etc/diamond-sync/config.toml
WorkingDirectory=/opt/diamond-sync-server
ExecStart=/opt/diamond-sync-server/.venv/bin/python /opt/diamond-sync-server/run.py --mode production
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

# Post-install: crea utente, virtualenv, segreti casuali al primo avvio e attiva il servizio
cat > "${BUILD_DIR}/DEBIAN/postinst" <<'EOF'
#!/usr/bin/env bash
set -e

if ! id -u diamondsync >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/diamond-sync --shell /usr/sbin/nologin diamondsync
fi

mkdir -p /var/lib/diamond-sync/data/backups /var/lib/diamond-sync/logs
chown -R diamondsync:diamondsync /var/lib/diamond-sync

if grep -q "CHANGE_ME_STRONG_PASSWORD" /etc/diamond-sync/config.toml 2>/dev/null; then
  ADMIN_PW=$(python3 -c "import secrets; print('Dmd-' + secrets.token_urlsafe(12))")
  JWT_SEC=$(python3 -c "import secrets; print(secrets.token_hex(32))")
  ENC_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")
  SESS_SEC=$(python3 -c "import secrets; print(secrets.token_hex(32))")
  sed -i "s|CHANGE_ME_STRONG_PASSWORD|${ADMIN_PW}|g" /etc/diamond-sync/config.toml
  sed -i "s|CHANGE_ME_RANDOM_HEX_64|${JWT_SEC}|g" /etc/diamond-sync/config.toml
  sed -i "s|CHANGE_ME_RANDOM_ENCRYPTION_KEY|${ENC_KEY}|g" /etc/diamond-sync/config.toml
  sed -i "s|CHANGE_ME_RANDOM_SESSION_KEY|${SESS_SEC}|g" /etc/diamond-sync/config.toml
  echo "Diamond Sync Server: password admin generata -> ${ADMIN_PW} (salvata in /etc/diamond-sync/config.toml)"
fi

chown root:diamondsync /etc/diamond-sync/config.toml
chmod 640 /etc/diamond-sync/config.toml

python3 -m venv /opt/diamond-sync-server/.venv
/opt/diamond-sync-server/.venv/bin/pip install --upgrade pip >/dev/null
/opt/diamond-sync-server/.venv/bin/pip install -r /opt/diamond-sync-server/requirements.txt

if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload || true
  systemctl enable --now diamond-sync.service || true
fi
EOF
chmod 755 "${BUILD_DIR}/DEBIAN/postinst"

# Pre-remove: ferma il servizio prima della disinstallazione
cat > "${BUILD_DIR}/DEBIAN/prerm" <<'EOF'
#!/usr/bin/env bash
set -e
if [ "$1" = "remove" ] && command -v systemctl >/dev/null 2>&1; then
  systemctl stop diamond-sync.service || true
  systemctl disable diamond-sync.service || true
fi
EOF
chmod 755 "${BUILD_DIR}/DEBIAN/prerm"

mkdir -p "${ROOT_DIR}/dist"
dpkg-deb --build --root-owner-group "${BUILD_DIR}" "${OUT_DEB}"
echo "==> Pacchetto .deb creato: ${OUT_DEB}"
