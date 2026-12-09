#!/usr/bin/env bash
#
# blue-toolkit - 1 command installer / updater  (made by blue)
#
#   curl -fsSL https://raw.githubusercontent.com/alaxaishere-cmyk/blue-toolkit/main/install_blue_toolkit.sh | bash
#
# What it does
#   1. installs git + python3 + venv (any distro)
#   2. clones or updates blue-toolkit (your config/ and data/ are always kept)
#   3. builds a venv and installs every captcha dependency (numpy / pillow / onnxruntime)
#   4. runs the captcha doctor so you can see the solver working
#   5. installs a systemd service (falls back to nohup on containers)
#
set -Eeuo pipefail

APP_NAME="blue-toolkit"
BRAND="BLUE TOOLKIT"
REPO_URL="${BLUE_TOOLKIT_REPO:-https://github.com/alaxaishere-cmyk/blue-toolkit.git}"
# If this script sits inside a downloaded/extracted blue-toolkit folder, install
# in place - otherwise clone into $HOME/blue-toolkit.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$SCRIPT_DIR/neura.py" ] && [ -d "$SCRIPT_DIR/modules" ]; then
    DEFAULT_DIR="$SCRIPT_DIR"
else
    DEFAULT_DIR="$HOME/blue-toolkit"
fi
INSTALL_DIR="${BLUE_TOOLKIT_DIR:-$DEFAULT_DIR}"
SELF_COPY="$SCRIPT_DIR/install_blue_toolkit.sh"
SERVICE_NAME="blue-toolkit"
DASH_PORT="${BLUE_TOOLKIT_PORT:-8000}"

RED="\033[1;31m"; GREEN="\033[1;32m"; CYAN="\033[1;36m"; YELLOW="\033[1;33m"; BLUE="\033[1;34m"; DIM="\033[2m"; RESET="\033[0m"

info()  { echo -e "${CYAN}[*]${RESET} $1"; }
ok()    { echo -e "${GREEN}[OK]${RESET} $1"; }
warn()  { echo -e "${YELLOW}[!]${RESET} $1"; }
fail()  { echo -e "${RED}[X]${RESET} $1"; exit 1; }
step()  { echo -e "\n${BLUE}==>${RESET} ${BLUE}$1${RESET}"; }

need_root() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    elif command -v sudo >/dev/null 2>&1; then
        sudo "$@"
    else
        fail "root privileges required for: $*"
    fi
}

step "1/7 checking system"
command -v curl >/dev/null 2>&1 || need_root sh -c "$(command -v apt-get >/dev/null && echo 'apt-get install -y curl' || echo 'true')" || true

find_python() {
    for cmd in python3.12 python3.11 python3.10 python3 python; do
        if command -v "$cmd" >/dev/null 2>&1; then
            if "$cmd" - <<'PY'
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
PY
            then
                echo "$cmd"
                return 0
            fi
        fi
    done
    return 1
}

install_packages() {
    if command -v apt-get >/dev/null 2>&1; then
        need_root apt-get update -y
        need_root apt-get install -y git python3 python3-pip python3-venv python3-full curl
    elif command -v dnf >/dev/null 2>&1; then
        need_root dnf install -y git python3 python3-pip python3-virtualenv curl
    elif command -v yum >/dev/null 2>&1; then
        need_root yum install -y git python3 python3-pip curl
    elif command -v pacman >/dev/null 2>&1; then
        need_root pacman -Sy --noconfirm git python python-pip curl
    elif command -v apk >/dev/null 2>&1; then
        need_root apk add python3 py3-pip git curl gcc musl-dev python3-dev
    else
        fail "unsupported package manager - install git/python3 manually"
    fi
}

PY_CMD="$(find_python || true)"
if [ -z "$PY_CMD" ] || ! command -v git >/dev/null 2>&1; then
    warn "git / python3.10+ missing - installing..."
    install_packages
    PY_CMD="$(find_python || true)"
fi
[ -n "$PY_CMD" ] || fail "python 3.10+ could not be installed"
command -v git >/dev/null 2>&1 || fail "git could not be installed"
ok "python: $($PY_CMD --version 2>&1) | git: $(git --version | awk '{print $3}')"

step "2/7 fetching $BRAND"
BACKUP_DIR="$(mktemp -d)"
if [ ! -d "$INSTALL_DIR/.git" ] && [ -f "$INSTALL_DIR/neura.py" ]; then
    info "using the local blue-toolkit folder - no download needed"
elif [ -d "$INSTALL_DIR/.git" ]; then
    info "existing install found - updating (config & data are preserved)"
    mkdir -p "$BACKUP_DIR"
    for keep in config data; do
        [ -d "$INSTALL_DIR/$keep" ] && cp -a "$INSTALL_DIR/$keep" "$BACKUP_DIR/" || true
    done
    git -C "$INSTALL_DIR" fetch --depth 1 origin main >/dev/null 2>&1 || warn "fetch failed, continuing"
    git -C "$INSTALL_DIR" reset --hard origin/main >/dev/null 2>&1 || warn "update skipped"
else
    info "cloning into $INSTALL_DIR"
    rm -rf "$INSTALL_DIR"
    git clone --depth 1 "$REPO_URL" "$INSTALL_DIR" || fail "clone failed (repo private or no network)"
fi
cd "$INSTALL_DIR"

for keep in config data; do
    if [ -d "$BACKUP_DIR/$keep" ]; then
        rm -rf "$INSTALL_DIR/$keep"
        cp -a "$BACKUP_DIR/$keep" "$INSTALL_DIR/$keep"
        ok "kept previous $keep/ (accounts, settings, stats)"
    fi
done
rm -rf "$BACKUP_DIR"


step "3/7 importing data from an existing installation"
MIGRATED_FROM=""
SHIPPED_SETTINGS="$(mktemp)"
cp "$INSTALL_DIR/config/settings.json" "$SHIPPED_SETTINGS" 2>/dev/null || true

migrate_legacy() {
    legacy="$1"
    [ -d "$legacy/config" ] || return 1
    [ -f "$legacy/config/accounts.json" ] || return 1
    real_legacy="$(cd "$legacy" && pwd -P)"
    real_target="$(cd "$INSTALL_DIR" && pwd -P)"
    [ "$real_legacy" = "$real_target" ] && return 1

    did=0
    if ! grep -q '"token"' "$INSTALL_DIR/config/accounts.json" 2>/dev/null; then
        cp -f "$legacy/config/accounts.json" "$INSTALL_DIR/config/accounts.json" && did=1
    fi
    if grep -q 'bluetoolkit_default_password_change_me' "$INSTALL_DIR/config/auth.json" 2>/dev/null && [ -f "$legacy/config/auth.json" ]; then
        cp -f "$legacy/config/auth.json" "$INSTALL_DIR/config/auth.json" && did=1
    fi
    if grep -q '"proxies": *\[ *\]' "$INSTALL_DIR/config/proxies.json" 2>/dev/null && [ -f "$legacy/config/proxies.json" ]; then
        cp -f "$legacy/config/proxies.json" "$INSTALL_DIR/config/proxies.json" && did=1
    fi
    if [ -f "$legacy/config/settings.json" ] && [ -s "$SHIPPED_SETTINGS" ]; then
        if cmp -s "$INSTALL_DIR/config/settings.json" "$SHIPPED_SETTINGS"; then
            cp -f "$legacy/config/settings.json" "$INSTALL_DIR/config/settings.json" && did=1
        fi
    fi
    if [ -d "$legacy/data" ]; then
        mkdir -p "$INSTALL_DIR/data"
        cp -n "$legacy/data/"*.json "$INSTALL_DIR/data/" 2>/dev/null || true
    fi
    if [ "$did" -eq 1 ]; then
        ok "imported accounts / settings from $legacy"
        MIGRATED_FROM="$legacy"
    fi
    return 0
}

for legacy in "${NEURASELF_LEGACY_DIR:-}" "$HOME/neuraself" "$HOME/neura-self" "/root/neuraself" "/home/noir/neuraself" "/root/neura-self" "$HOME/blue-toolkit-old"; do
    [ -n "$legacy" ] || continue
    migrate_legacy "$legacy" || true
done
rm -f "$SHIPPED_SETTINGS"

"$PY_CMD" - "$INSTALL_DIR/config/settings.json" <<'PYEOF' || true
import json, sys
path = sys.argv[1]
try:
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
except Exception:
    raise SystemExit(0)
security = data.setdefault("security", {})
solver = security.setdefault("captcha_solver", {})
solver.setdefault("service", "captchaly")
solver["enabled"] = True
for field in ("captchaly_api_key", "yescaptcha_api_key", "nopecha_api_key", "anticaptcha_api_key"):
    solver.setdefault(field, "")
solver.setdefault("letterword", {"enabled": True, "retries": 3})
with open(path, "w", encoding="utf-8") as handle:
    json.dump(data, handle, indent=4)
PYEOF

if [ -n "$MIGRATED_FROM" ]; then
    ok "old data migrated - your IDs, keys and settings are already inside blue-toolkit"
else
    info "fresh install - nothing to import"
fi

step "4/7 creating virtual environment"
if [ ! -d "$INSTALL_DIR/venv" ]; then
    "$PY_CMD" -m venv "$INSTALL_DIR/venv" || fail "venv creation failed (install python3-venv)"
fi
VENV_PY="$INSTALL_DIR/venv/bin/python"
"$VENV_PY" -m pip install --upgrade pip setuptools wheel >/dev/null 2>&1 || warn "pip upgrade failed"

step "5/7 installing dependencies (this can take a few minutes)"
"$VENV_PY" -m pip install -r requirements.txt || {
    warn "first attempt failed - retrying once without cache"
    "$VENV_PY" -m pip install --no-cache-dir -r requirements.txt || fail "dependency install failed"
}
ok "dependencies installed"

step "6/7 running setup + captcha doctor"
"$VENV_PY" neura_setup.py --setup-only || warn "setup reported warnings (bot will self-repair on start)"
if [ -f captcha_doctor.py ]; then
    "$VENV_PY" captcha_doctor.py || warn "captcha doctor reported issues"
fi

step "7/7 starting $BRAND"
HAVE_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    HAVE_SYSTEMD=1
fi

if [ "$HAVE_SYSTEMD" -eq 1 ]; then
    SYSTEM_PY="$VENV_PY"
    need_root tee "/etc/systemd/system/${SERVICE_NAME}.service" >/dev/null <<EOF
[Unit]
Description=blue-toolkit (made by blue)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
ExecStart=$SYSTEM_PY $INSTALL_DIR/neura.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF
    need_root systemctl daemon-reload
    need_root systemctl enable "${SERVICE_NAME}" >/dev/null 2>&1 || true
    need_root systemctl restart "${SERVICE_NAME}" || fail "service failed to start"
    sleep 6
    ok "systemd service '${SERVICE_NAME}' is running"
    echo -e "${DIM}   logs: journalctl -u ${SERVICE_NAME} -f${RESET}"
else
    pkill -f "[n]eura.py" >/dev/null 2>&1 || true
    nohup "$VENV_PY" neura.py > "$INSTALL_DIR/blue-toolkit.out" 2>&1 &
    sleep 5
    ok "started with nohup (pid $!)"
    echo -e "${DIM}   logs: tail -f $INSTALL_DIR/blue-toolkit.out${RESET}"
fi

IP_ADDR="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ -n "${IP_ADDR:-}" ] || IP_ADDR="<your-vps-ip>"

echo
echo -e "${GREEN}┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈${RESET}"
echo -e "${GREEN}  ${BRAND} installed - made by blue${RESET}"
echo -e "${GREEN}┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈${RESET}"
echo -e "  folder   : ${CYAN}$INSTALL_DIR${RESET}"
echo -e "  dashboard: ${CYAN}http://$IP_ADDR:$DASH_PORT${RESET}   (user: admin / pass: config/auth.json)"
echo -e "  start    : ${CYAN}systemctl start $SERVICE_NAME${RESET}   (or: cd $INSTALL_DIR && venv/bin/python neura.py)"
echo -e "  stop     : ${CYAN}systemctl stop $SERVICE_NAME${RESET}"
echo -e "  captcha  : ${CYAN}$VENV_PY captcha_doctor.py --online${RESET}"
echo -e "  update   : ${CYAN}bash $INSTALL_DIR/install_blue_toolkit.sh${RESET}"
echo -e "${GREEN}┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈${RESET}"
echo
warn "first run: open the dashboard and add your Discord token(s) in Accounts, then enable Captcha Solver in Security."
