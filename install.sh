#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="neuraself-bot"
VENV_DIR="${APP_DIR}/.venv"
ENV_FILE="${APP_DIR}/.env"
BACKUP_ENV="/tmp/.neuraself_bot_env.bak"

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
echo "   ✦  NEXCORD DIGITAL SERVICE  •  CLOUD BOT INSTALLER  ✦   "
echo "============================================================"

# Restore backed-up .env from update one-liner if present
if [[ ! -f "${ENV_FILE}" && -f "${BACKUP_ENV}" ]]; then
    cp "${BACKUP_ENV}" "${ENV_FILE}"
    chmod 600 "${ENV_FILE}"
    rm -f "${BACKUP_ENV}"
fi

echo "[1/3] Installing Python & required packages..."
${SUDO} env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get update -y
${SUDO} env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get install -y \
    python3 python3-venv python3-pip python3-full procps fonts-dejavu-core

echo "[2/3] Setting up virtual environment & Discord dependencies..."
python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --upgrade pip -q
"${VENV_DIR}/bin/pip" install -r "${APP_DIR}/requirements.txt" -q

validate_discord_token() {
    local tok="$1"
    "${VENV_DIR}/bin/python" - "$tok" <<'PYEOF'
import sys, urllib.request, urllib.error
token = sys.argv[1].strip()
if not token or token == "your_discord_bot_token_here":
    sys.exit(1)
req = urllib.request.Request(
    "https://discord.com/api/v10/users/@me",
    headers={
        "Authorization": f"Bot {token}",
        "User-Agent": "DiscordBot (https://github.com/alaxaishere-cmyk/automation, 1.0)",
    },
)
try:
    with urllib.request.urlopen(req, timeout=8) as resp:
        sys.exit(0 if resp.status == 200 else 1)
except urllib.error.HTTPError as e:
    # 401 means token is invalid/reset; other HTTP codes or network hiccups don't invalidate
    sys.exit(1 if e.code == 401 else 0)
except Exception:
    sys.exit(0)
PYEOF
}

EXISTING_TOKEN="${DISCORD_BOT_TOKEN:-}"
if [[ -z "${EXISTING_TOKEN}" && -f "${ENV_FILE}" ]]; then
    EXISTING_TOKEN="$(grep -E '^DISCORD_BOT_TOKEN=' "${ENV_FILE}" | head -n1 | cut -d'=' -f2- || true)"
fi

if [[ -n "${EXISTING_TOKEN}" ]] && validate_discord_token "${EXISTING_TOKEN}"; then
    echo "[OK] Valid Discord Bot Token detected."
    FINAL_TOKEN="${EXISTING_TOKEN}"
else
    if [[ -n "${EXISTING_TOKEN}" && "${EXISTING_TOKEN}" != "your_discord_bot_token_here" ]]; then
        echo "[!] Previous Discord Bot Token is expired or invalid. Please enter a fresh token."
    fi
    echo ""
    echo "------------------------------------------------------------"
    while true; do
        if [[ -r /dev/tty ]]; then
            read -r -p "👉 Enter your Discord Bot Token: " FINAL_TOKEN </dev/tty
        else
            read -r -p "👉 Enter your Discord Bot Token: " FINAL_TOKEN
        fi
        if [[ -z "${FINAL_TOKEN}" ]]; then
            echo "⚠️ Token khali nahi ho sakta! Dubara paste karein."
            continue
        fi
        if validate_discord_token "${FINAL_TOKEN}"; then
            break
        else
            echo "❌ Invalid Discord Bot Token (401 Unauthorized)! Kripya Discord Developer Portal se sahi Bot Token copy karke paste karein."
        fi
    done
    echo "------------------------------------------------------------"
fi

if [[ ! -f "${ENV_FILE}" ]] || ! grep -q '^TARGET_COMMAND=' "${ENV_FILE}"; then
    cat > "${ENV_FILE}" <<EOF
DISCORD_BOT_TOKEN=${FINAL_TOKEN}
ALLOWED_USER_IDS=
CHANNEL_ID=
COMMAND_PREFIX=!
AUTO_CONFIRM=true
AUTO_YN_VALUE=n
TARGET_COMMAND=apt update && apt install -y python3-venv python3-full && cd /home/noir/neuraself && python3 -m venv venv && source venv/bin/activate && pip install rich && python3 neura_setup.py
EOF
else
    # Update token and migrate AUTO_YN_VALUE=n in existing .env
    "${VENV_DIR}/bin/python" - "${ENV_FILE}" "${FINAL_TOKEN}" <<'PYEOF'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
tok = sys.argv[2]
txt = p.read_text(encoding="utf-8")
if re.search(r"^DISCORD_BOT_TOKEN=", txt, flags=re.M):
    txt = re.sub(r"^DISCORD_BOT_TOKEN=.*$", f"DISCORD_BOT_TOKEN={tok}", txt, flags=re.M)
else:
    txt = f"DISCORD_BOT_TOKEN={tok}\n" + txt
txt = re.sub(r"^AUTO_YES_VALUE=.*\n?", "", txt, flags=re.M)
if re.search(r"^AUTO_YN_VALUE=", txt, flags=re.M):
    txt = re.sub(r"^AUTO_YN_VALUE=.*$", "AUTO_YN_VALUE=n", txt, flags=re.M)
else:
    txt = txt.rstrip("\n") + "\nAUTO_YN_VALUE=n\n"
p.write_text(txt, encoding="utf-8")
PYEOF
fi
chmod 600 "${ENV_FILE}"

echo "[3/3] Stopping any old bot instances & starting fresh in background..."
# Stop any previous running instances so duplicate bots never conflict on Discord
if [[ -f "${APP_DIR}/bot.pid" ]]; then
    OLD_PID="$(cat "${APP_DIR}/bot.pid" || true)"
    if [[ -n "${OLD_PID}" ]]; then
        ${SUDO} kill -9 "${OLD_PID}" >/dev/null 2>&1 || true
    fi
fi
${SUDO} pkill -9 -f "python.*/bot\.py" >/dev/null 2>&1 || true
${SUDO} pkill -9 -f "neura_setup\.py" >/dev/null 2>&1 || true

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
    sleep 3

    echo ""
    echo "============================================================"
    echo " ✦ Nexcord Digital Service — Live & Running (24/7)!        "
    echo "============================================================"
    echo " Discord Commands : /panel  |  /apikey  |  /start  |  /stop"
    echo " Mention Shortcut : @Nexcord Digital Service               "
    echo " Check Bot Logs   : ${SUDO:+$SUDO }journalctl -u ${SERVICE_NAME} -f"
    echo "============================================================"
else
    # Container VPS without systemd (Docker / LXC / sshx)
    rm -f "${APP_DIR}/bot.log"
    ${SUDO} bash -c "cd '${APP_DIR}' && nohup '${VENV_DIR}/bin/python' '${APP_DIR}/bot.py' > '${APP_DIR}/bot.log' 2>&1 < /dev/null & echo \$! > '${APP_DIR}/bot.pid'"
    sleep 4

    echo ""
    if [[ -f "${APP_DIR}/bot.log" ]]; then
        echo "--- Nexcord Startup Log ---"
        cat "${APP_DIR}/bot.log" || true
        echo "---------------------------"
    fi
    echo "============================================================"
    echo " ✦ Nexcord Digital Service — Live & Running in Background! "
    echo "============================================================"
    echo " Discord Commands : /panel  |  /apikey  |  /start  |  /stop"
    echo " Mention Shortcut : @Nexcord Digital Service               "
    echo " Check Bot Logs   : tail -f ${APP_DIR}/bot.log"
    echo "============================================================"
fi
