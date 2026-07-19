#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/lingshan-ai}"
APP_USER="${APP_USER:-lingshan}"
ENV_FILE="${ENV_FILE:-/etc/lingshan-ai.env}"
DOMAIN="${DOMAIN:-_}"

if [[ ! -f "A.py" ]]; then
  echo "Please run this script from the project root directory."
  exit 1
fi

sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip nginx rsync

if ! id "${APP_USER}" >/dev/null 2>&1; then
  sudo useradd --system --create-home --home-dir "${APP_DIR}" --shell /usr/sbin/nologin "${APP_USER}"
fi

sudo mkdir -p "${APP_DIR}"
sudo rsync -a \
  --exclude ".git" \
  --exclude ".idea" \
  --exclude "node_modules" \
  --exclude "__pycache__" \
  --exclude "tmp" \
  --exclude "*.log" \
  ./ "${APP_DIR}/"

sudo chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"

sudo python3 -m venv "${APP_DIR}/venv"
sudo "${APP_DIR}/venv/bin/pip" install --upgrade pip
sudo "${APP_DIR}/venv/bin/pip" install -r "${APP_DIR}/requirements.txt"

if [[ ! -f "${ENV_FILE}" ]]; then
  sudo tee "${ENV_FILE}" >/dev/null <<'EOF'
FLASK_SECRET_KEY=please-change-this-secret
QIANFAN_APP_ID=your-qianfan-app-id
QIANFAN_TOKEN=your-qianfan-token
FLASK_DEBUG=0
GUNICORN_BIND=127.0.0.1:5000
WEB_CONCURRENCY=2
GUNICORN_THREADS=4
GUNICORN_TIMEOUT=180
EOF
  sudo chmod 640 "${ENV_FILE}"
fi

sudo cp "${APP_DIR}/deploy/lingshan-ai.service" /etc/systemd/system/lingshan-ai.service

sudo cp "${APP_DIR}/deploy/nginx-lingshan-ai.conf" /etc/nginx/sites-available/lingshan-ai
if [[ "${DOMAIN}" != "_" ]]; then
  sudo sed -i "s/server_name _;/server_name ${DOMAIN};/" /etc/nginx/sites-available/lingshan-ai
fi
sudo ln -sf /etc/nginx/sites-available/lingshan-ai /etc/nginx/sites-enabled/lingshan-ai
sudo rm -f /etc/nginx/sites-enabled/default

sudo systemctl daemon-reload
sudo systemctl enable lingshan-ai
sudo systemctl restart lingshan-ai
sudo nginx -t
sudo systemctl reload nginx

echo "Deployment finished."
echo "Service: sudo systemctl status lingshan-ai --no-pager"
echo "Logs:    sudo journalctl -u lingshan-ai -f"
