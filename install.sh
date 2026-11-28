#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="neuraself-bot"
VENV_DIR="${APP_DIR}/.venv"
ENV_FILE="${APP_DIR}/.env"

if [[ "${EUID}" -eq 0 ]]; then
    SUDO=""
else
    if command -v sudo >/dev/null 2>&1; then
        SUDO="sudo"
    else
        echo "[ERROR] Please run this installer as root (or install sudo)."
        exit 1
    fi
fi

echo "============================================================"
echo "   VPS Discord Bot All-in-One Installer (Start / Stop)      "
echo "============================================================"

echo "[1/3] Installing Python & required packages..."
${SUDO} env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get update -y
${SUDO} env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get install -y \
    python3 python3-venv python3-pip python3-full

echo "[2/3] Setting up virtual environment & Discord dependencies..."
python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --upgrade pip -q
"${VENV_DIR}/bin/pip" install -r "${APP_DIR}/requirements.txt" -q

EXISTING_TOKEN="${DISCORD_BOT_TOKEN:-}"
if [[ -z "${EXISTING_TOKEN}" && -f "${ENV_FILE}" ]]; then
    EXISTING_TOKEN="$(grep -E '^DISCORD_BOT_TOKEN=' "${ENV_FILE}" | head -n1 | cut -d'=' -f2- || true)"
fi

if [[ -z "${EXISTING_TOKEN}" || "${EXISTING_TOKEN}" == "your_discord_bot_token_here" ]]; then
    echo ""
    echo "------------------------------------------------------------"
    if [[ -r /dev/tty ]]; then
        read -r -p "👉 Enter your Discord Bot Token: " INPUT_TOKEN </dev/tty
        while [[ -z "${INPUT_TOKEN}" ]]; do
            echo "⚠️ Token khali nahi ho sakta! Dubara paste karein:"
            read -r -p "👉 Enter your Discord Bot Token: " INPUT_TOKEN </dev/tty
        done
    else
        read -r -p "👉 Enter your Discord Bot Token: " INPUT_TOKEN
        while [[ -z "${INPUT_TOKEN}" ]]; do
            echo "⚠️ Token khali nahi ho sakta! Dubara paste karein:"
            read -r -p "👉 Enter your Discord Bot Token: " INPUT_TOKEN
        done
    fi
    echo "------------------------------------------------------------"

    cat > "${ENV_FILE}" <<EOF
DISCORD_BOT_TOKEN=${INPUT_TOKEN}
ALLOWED_USER_IDS=
CHANNEL_ID=
COMMAND_PREFIX=!
AUTO_CONFIRM=true
AUTO_YES_VALUE=y
TARGET_COMMAND=apt update && apt install -y python3-venv python3-full && cd /home/noir/neuraself && python3 -m venv venv && source venv/bin/activate && pip install rich && python3 neura_setup.py
EOF
    chmod 600 "${ENV_FILE}"
else
    if [[ ! -f "${ENV_FILE}" ]]; then
        cat > "${ENV_FILE}" <<EOF
DISCORD_BOT_TOKEN=${EXISTING_TOKEN}
ALLOWED_USER_IDS=
CHANNEL_ID=
COMMAND_PREFIX=!
AUTO_CONFIRM=true
AUTO_YES_VALUE=y
TARGET_COMMAND=apt update && apt install -y python3-venv python3-full && cd /home/noir/neuraself && python3 -m venv venv && source venv/bin/activate && pip install rich && python3 neura_setup.py
EOF
        chmod 600 "${ENV_FILE}"
    fi
    echo "[OK] Existing Discord Bot Token detected."
fi

echo "[3/3] Starting Discord Bot automatically in background..."
if [[ -d /run/systemd/system ]] && command -v systemctl >/dev/null 2>&1; then
    SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
    ${SUDO} tee "${SERVICE_FILE}" >/dev/null <<EOF
[Unit]
Description=VPS Discord Start/Stop Controller Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=${APP_DIR}
EnvironmentFile=${APP_DIR}/.env
ExecStart=${VENV_DIR}/bin/python ${APP_DIR}/bot.py
Restart=always
RestartSec=5
KillMode=control-group

[Install]
WantedBy=multi-user.target
EOF

    ${SUDO} systemctl daemon-reload
    ${SUDO} systemctl enable "${SERVICE_NAME}" >/dev/null 2>&1 || true
    ${SUDO} systemctl restart "${SERVICE_NAME}"
    sleep 2

    echo ""
    echo "============================================================"
    echo " ✅ Bot Successfully Installed & Auto-Started (24/7)!"
    echo "============================================================"
    echo " Discord Commands : /panel  |  /start  |  /stop  |  /status"
    echo " Prefix Commands  : !panel  |  !start  |  !stop  |  !status"
    echo " Check Bot Logs   : ${SUDO:+$SUDO }journalctl -u ${SERVICE_NAME} -f"
    echo "============================================================"
else
    # Fallback for container VPS without systemd (Docker / LXC / OpenVZ)
    if [[ -f "${APP_DIR}/bot.pid" ]]; then
        OLD_PID="$(cat "${APP_DIR}/bot.pid" || true)"
        if [[ -n "${OLD_PID}" ]]; then
            ${SUDO} kill "${OLD_PID}" >/dev/null 2>&1 || true
        fi
    fi
    ${SUDO} bash -c "nohup '${VENV_DIR}/bin/python' '${APP_DIR}/bot.py' > '${APP_DIR}/bot.log' 2>&1 & echo \$! > '${APP_DIR}/bot.pid'"
    sleep 2

    echo ""
    echo "============================================================"
    echo " ✅ Bot Successfully Installed & Auto-Started in Background!"
    echo "============================================================"
    echo " Discord Commands : /panel  |  /start  |  /stop  |  /status"
    echo " Prefix Commands  : !panel  |  !start  |  !stop  |  !status"
    echo " Check Bot Logs   : tail -f ${APP_DIR}/bot.log"
    echo "============================================================"
fi
