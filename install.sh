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

echo "[1/4] Installing Python & required system packages..."
${SUDO} env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get update -y
${SUDO} env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get install -y \
    git python3 python3-venv python3-pip python3-full procps fonts-dejavu-core

echo "[2/4] Detecting or provisioning NeuraSelf engine..."
DETECTED_NEURA_DIR=""
for cand in "/root/neuraself" "/home/noir/neuraself" "/root/neura-self"; do
    if [[ -f "${cand}/neura.py" || -f "${cand}/neura_setup.py" ]]; then
        DETECTED_NEURA_DIR="${cand}"
        break
    fi
done

FRESH_ENGINE=0
if [[ -z "${DETECTED_NEURA_DIR}" ]]; then
    if [[ -d "/home/noir" ]]; then
        TARGET_NEURA_DIR="/home/noir/neuraself"
    else
        TARGET_NEURA_DIR="/root/neuraself"
    fi
    if [[ -f "${APP_DIR}/blue-toolkit/neura.py" ]]; then
        # Is repo ka engine (blue-toolkit) hi use karo - upstream mein captcha fixes nahi hain
        echo "   -> Fresh VPS: copying blue-toolkit engine to ${TARGET_NEURA_DIR} ..."
        ${SUDO} mkdir -p "${TARGET_NEURA_DIR}"
        ${SUDO} cp -a "${APP_DIR}/blue-toolkit/." "${TARGET_NEURA_DIR}/"
        DETECTED_NEURA_DIR="${TARGET_NEURA_DIR}"
        FRESH_ENGINE=1
    fi
fi

if [[ -z "${DETECTED_NEURA_DIR}" ]]; then
    DETECTED_NEURA_DIR="$(${SUDO} find /root /home -maxdepth 3 \( -name "neura.py" -o -name "neura_setup.py" \) -printf "%h\n" 2>/dev/null | head -n 1 || true)"
fi

if [[ -z "${DETECTED_NEURA_DIR}" ]]; then
    DETECTED_NEURA_DIR="${TARGET_NEURA_DIR}"
    echo "   -> Fresh VPS detected! Auto-cloning NeuraSelf (upstream fallback) to ${DETECTED_NEURA_DIR}..."
    ${SUDO} git clone -q https://github.com/routo-loop/neura-self.git "${DETECTED_NEURA_DIR}" || true
fi

if [[ "${FRESH_ENGINE}" == "1" && -f "${DETECTED_NEURA_DIR}/config/auth.json" ]]; then
    DASH_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
    ${SUDO} python3 - "${DETECTED_NEURA_DIR}/config/auth.json" "${DASH_PASS}" <<'PYEOF'
import json, secrets, sys
path, pw = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as f:
    cfg = json.load(f)
cfg["password"] = pw
cfg["secret_key"] = secrets.token_hex(32)
with open(path, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=4)
PYEOF
    echo "============================================================"
    echo " DASHBOARD LOGIN  ->  user: admin   password: ${DASH_PASS}"
    echo " (This password is shown only once - save it now)"
    echo "============================================================"
fi

if [[ -d "${DETECTED_NEURA_DIR}" ]]; then
    echo "   -> NeuraSelf ready at: ${DETECTED_NEURA_DIR}"
    if [[ ! -x "${DETECTED_NEURA_DIR}/venv/bin/python" ]]; then
        echo "   -> Preparing NeuraSelf Python venv & dependencies..."
        ${SUDO} python3 -m venv "${DETECTED_NEURA_DIR}/venv"
        ${SUDO} "${DETECTED_NEURA_DIR}/venv/bin/pip" install --upgrade pip -q
        ${SUDO} "${DETECTED_NEURA_DIR}/venv/bin/pip" install rich -q
        if [[ -f "${DETECTED_NEURA_DIR}/requirements.txt" ]]; then
            if ! ${SUDO} "${DETECTED_NEURA_DIR}/venv/bin/pip" install -r "${DETECTED_NEURA_DIR}/requirements.txt" -q; then
                echo "   [WARN] Engine dependencies did not fully install. Manual: ${DETECTED_NEURA_DIR}/venv/bin/pip install -r ${DETECTED_NEURA_DIR}/requirements.txt"
            fi
        fi
    fi
fi

echo "[3/4] Setting up Nexcord controller environment..."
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
            echo "⚠️ Token cannot be empty! Paste it again."
            continue
        fi
        if validate_discord_token "${FINAL_TOKEN}"; then
            break
        else
            echo "❌ Invalid Discord Bot Token (401 Unauthorized)! Copy the correct Bot Token from the Discord Developer Portal and paste it."
        fi
    done
    echo "------------------------------------------------------------"
fi

OWNER_ID_INPUT=""
if [[ -r /dev/tty ]]; then
    while true; do
        read -r -p "👉 Paste your Discord User ID (numbers only; the bot takes commands only from this ID): " OWNER_ID_INPUT </dev/tty
        OWNER_ID_INPUT="$(echo "${OWNER_ID_INPUT}" | tr -d '[:space:]')"
        if [[ "${OWNER_ID_INPUT}" =~ ^[0-9]{5,25}$ ]]; then
            break
        fi
        echo "❌ Please enter numbers only (your Discord User ID)."
    done
fi

if [[ -f "${DETECTED_NEURA_DIR}/neura.py" ]]; then
    SMART_TARGET_CMD="cd ${DETECTED_NEURA_DIR} && ( [ -d venv ] || python3 -m venv venv ) && source venv/bin/activate && python3 neura.py"
else
    SMART_TARGET_CMD="apt update && apt install -y python3-venv python3-full && cd ${DETECTED_NEURA_DIR} && python3 -m venv venv && source venv/bin/activate && pip install rich && python3 neura_setup.py"
fi

if [[ ! -f "${ENV_FILE}" ]] || ! grep -q '^TARGET_COMMAND=' "${ENV_FILE}"; then
    cat > "${ENV_FILE}" <<EOF
DISCORD_BOT_TOKEN=${FINAL_TOKEN}
ALLOWED_USER_IDS=
CHANNEL_ID=
COMMAND_PREFIX=!
AUTO_CONFIRM=true
AUTO_YN_VALUE=n
NEURASELF_DIR=${DETECTED_NEURA_DIR}
TARGET_COMMAND=${SMART_TARGET_CMD}
EOF
else
    "${VENV_DIR}/bin/python" - "${ENV_FILE}" "${FINAL_TOKEN}" "${DETECTED_NEURA_DIR}" "${SMART_TARGET_CMD}" <<'PYEOF'
import os, pathlib, re, sys
p = pathlib.Path(sys.argv[1])
tok = sys.argv[2]
detected_dir = sys.argv[3]
smart_cmd = sys.argv[4]
txt = p.read_text(encoding="utf-8")

# Token ko hamesha SINGLE line me rakho: duplicate lines systemd me aakhri
# wali jeetati hai (purana token) -> "401 Improper token" ka classic reason.
tok = tok.replace("\r", "").replace("\n", "").strip().strip('"').strip("'").strip()
lines = [l.rstrip("\r") for l in txt.splitlines()]
out, seen = [], False
for line in lines:
    s_line = line.strip()
    if s_line.startswith("DISCORD_BOT_TOKEN=") or s_line.startswith("export DISCORD_BOT_TOKEN="):
        if not seen:
            out.append(f"DISCORD_BOT_TOKEN={tok}")
            seen = True
        continue  # duplicates / export form drop
    out.append(line)
if not seen:
    out.insert(0, f"DISCORD_BOT_TOKEN={tok}")
txt = "\n".join(out).rstrip("\n") + "\n"

txt = re.sub(r"^AUTO_YES_VALUE=.*\n?", "", txt, flags=re.M)
if re.search(r"^AUTO_YN_VALUE=", txt, flags=re.M):
    txt = re.sub(r"^AUTO_YN_VALUE=.*$", "AUTO_YN_VALUE=n", txt, flags=re.M)
else:
    txt = txt.rstrip("\n") + "\nAUTO_YN_VALUE=n\n"

# Heal TARGET_COMMAND automatically if its `cd <dir>` points to a missing directory
m = re.search(r"^TARGET_COMMAND=(.*)$", txt, flags=re.M)
if m:
    cd_m = re.search(r"\bcd\s+([^\s&;|]+)", m.group(1))
    if cd_m and not os.path.isdir(cd_m.group(1).strip("\"'")) and os.path.isdir(detected_dir):
        txt = re.sub(r"^TARGET_COMMAND=.*$", f"TARGET_COMMAND={smart_cmd}", txt, flags=re.M)

if not re.search(r"^NEURASELF_DIR=", txt, flags=re.M) and os.path.isdir(detected_dir):
    txt = txt.rstrip("\n") + f"\nNEURASELF_DIR={detected_dir}\n"

p.write_text(txt, encoding="utf-8")
PYEOF
fi
if [[ -n "${OWNER_ID_INPUT}" ]]; then
    if grep -q '^OWNER_IDS=' "${ENV_FILE}"; then
        sed -i "s/^OWNER_IDS=.*/OWNER_IDS=${OWNER_ID_INPUT}/" "${ENV_FILE}"
    else
        echo "OWNER_IDS=${OWNER_ID_INPUT}" >> "${ENV_FILE}"
    fi
fi
chmod 600 "${ENV_FILE}"

echo "[4/4] Stopping any old bot instances & starting fresh in background..."
if [[ -f "${APP_DIR}/bot.pid" ]]; then
    OLD_PID="$(cat "${APP_DIR}/bot.pid" || true)"
    if [[ -n "${OLD_PID}" ]]; then
        ${SUDO} kill -9 "${OLD_PID}" >/dev/null 2>&1 || true
    fi
fi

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
    if systemctl is-active --quiet "${SERVICE_NAME}"; then
        echo "[OK] Bot service is RUNNING - the bot should now be online on Discord."
    else
        echo "[!] Bot service is not running. Check logs: journalctl -u ${SERVICE_NAME} -n 80 --no-pager"
    fi

    echo ""
    echo "============================================================"
    echo " ✦ Nexcord Digital Service — Live & Running (24/7)!        "
    echo "============================================================"
    echo " Discord Commands : /panel | /accounts | /apikey | /backup | /restore"
    echo " Mention Shortcut : @Nexcord Digital Service               "
    echo " Check Bot Logs   : ${SUDO:+$SUDO }journalctl -u ${SERVICE_NAME} -f"
    echo "============================================================"
else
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
    echo " Discord Commands : /panel | /accounts | /apikey | /backup | /restore"
    echo " Mention Shortcut : @Nexcord Digital Service               "
    echo " Check Bot Logs   : tail -f ${APP_DIR}/bot.log"
    echo "============================================================"
fi
