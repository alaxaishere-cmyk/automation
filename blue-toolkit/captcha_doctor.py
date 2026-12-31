# This file is part of blue-toolkit.
# blue-toolkit is a fork of NeuraSelf-UwU by Routo.
# Copyright (c) 2025-Present Routo (NeuraSelf-UwU)
# Copyright (c) 2025-Present blue (blue-toolkit)
#
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# You should have received a copy of the GNU General Public License
# along with blue-toolkit. If not, see <https://www.gnu.org/licenses/>.

"""
Author: blue (fork of Routo's NeuraSelf-UwU)
blue-toolkit - https://github.com/alaxaishere-cmyk/blue-toolkit

captcha_doctor.py - one command health check for the whole captcha stack.

    python3 captcha_doctor.py            # offline engine test
    python3 captcha_doctor.py --online   # + live API key / sitekey test

It prints exactly which engine works, how accurate it is on synthetic OwO
"letterword" captchas, and what to fix if something is missing.
"""

import base64
import io
import json
import os
import random
import re
import sys
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

SITEKEY_PATTERNS = (
    r'data-sitekey=["\']([0-9a-fA-F-]{30,40})["\']',
    r'sitekey["\']?\s*[:=]\s*["\']([0-9a-fA-F-]{30,40})["\']',
    r'hcaptcha\.render\([^)]*?["\']([0-9a-fA-F-]{30,40})["\']',
    r'["\']([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})["\']',
)

OK = "\033[1;32m[OK]\033[0m"
WARN = "\033[1;33m[!!]\033[0m"
FAIL = "\033[1;31m[XX]\033[0m"
INFO = "\033[1;36m[--]\033[0m"


def line(char="-"):
    return char * 68


def check_dependencies():
    print(line("="))
    print("1) DEPENDENCIES")
    print(line("="))
    missing = []
    for module, package in (("numpy", "numpy"), ("PIL", "pillow"), ("onnxruntime", "onnxruntime")):
        try:
            __import__(module)
            print(f"{OK} {module} installed")
        except ImportError:
            print(f"{FAIL} {module} missing -> pip install {package}")
            missing.append(package)
    for module in ("aiohttp", "discord"):
        try:
            __import__(module)
            print(f"{OK} {module} installed")
        except ImportError:
            print(f"{WARN} {module} missing -> pip install -r requirements.txt")
    return missing


def synthetic_captcha(letters):
    """Build a captcha from the official glyph masks (same shapes OwO uses)."""
    from PIL import Image
    from modules.nhuntbotsolver import NeuraSolver

    glyphs = {
        char: Image.open(io.BytesIO(base64.b64decode(mask))).convert("RGBA")
        for char, mask in NeuraSolver.MASKS.items()
    }
    images = [glyphs[c] for c in letters]
    width = sum(img.width for img in images) + 8 * len(images)
    height = max(img.height for img in images) + 8
    canvas = Image.new("RGBA", (width, height), (33, 33, 33, 255))
    x = 4
    for img in images:
        canvas.alpha_composite(img, (x, (height - img.height) // 2))
        x += img.width + 8
    return canvas.convert("RGB")


class DummyBot:
    base_dir = BASE_DIR

    def log(self, level, message):
        pass


def check_engines():
    print()
    print(line("="))
    print("2) LETTERWORD IMAGE ENGINES")
    print(line("="))

    try:
        from modules.captcha_solver import CaptchaSolver
    except Exception as exc:
        print(f"{FAIL} could not import modules.captcha_solver: {exc}")
        return None

    solver = CaptchaSolver(DummyBot())
    report = solver.self_test()
    print(f"{INFO} active engines: {', '.join(report['engines']) or 'NONE'}")
    print(f"{INFO} model: {report['model_path']} (found={report['model_found']})")
    if report.get("input_shape"):
        print(f"{INFO} model input {report['input_shape']} -> output {report.get('output_shape')}")

    if "template" not in report["engines"]:
        print(f"{FAIL} template engine unavailable (numpy/Pillow missing?)")
    if "onnx" not in report["engines"]:
        print(f"{WARN} onnx engine unavailable - template engine still solves captchas")

    random.seed(2024)
    total = 20
    exact_hits = cascade_hits = 0
    for _ in range(total):
        letters = "".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(5))
        image = synthetic_captcha(letters)
        try:
            direct = solver._template_solver.solve_sync(image, letter_count=5) if solver._template_solver else ""
        except Exception:
            direct = ""
        exact_hits += 1 if direct == letters else 0
        try:
            best = solver.solve_pil_candidates(image, 5)
        except Exception:
            best = []
        cascade_hits += 1 if best and best[0][0] == letters else 0

    exact_rate = exact_hits * 100 // total
    cascade_rate = cascade_hits * 100 // total
    print(f"{INFO} template exact match : {exact_hits}/{total} ({exact_rate}%)")
    print(f"{INFO} full cascade         : {cascade_hits}/{total} ({cascade_rate}%)")
    if cascade_rate >= 90:
        print(f"{OK} image captcha engine healthy")
    elif cascade_rate >= 60:
        print(f"{WARN} image engine works but accuracy is low")
    else:
        print(f"{FAIL} image engine accuracy too low - send this output to support")
    return solver


def load_settings():
    path = os.path.join(BASE_DIR, "config", "settings.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return {}


def check_hcaptcha_config(online=False):
    print()
    print(line("="))
    print("3) HCAPTCHA (web) SOLVER")
    print(line("="))

    settings = load_settings()
    solver_cfg = settings.get("security", {}).get("captcha_solver", {})
    enabled = solver_cfg.get("enabled", False)
    service = (solver_cfg.get("service") or "captchaly").lower()
    key = solver_cfg.get(f"{service}_api_key", "")

    print(f"{INFO} service = {service}")
    print(f"{INFO} enabled = {enabled}")
    if key:
        print(f"{OK} {service} API key present (••••{key[-4:]})")
    else:
        print(f"{FAIL} no {service} API key configured (dashboard -> Security)")

    if not key:
        return

    if not online:
        print(f"{INFO} run with --online to test the key balance + live sitekey")
        return

    print(f"{INFO} checking balance...")
    try:
        if service == "captchaly":
            url = f"https://v1.captchaly.com/account?apikey={key}"
            with urllib.request.urlopen(url, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            balance = float(data.get("balance", 0))
            if balance > 0.005:
                print(f"{OK} Captchaly balance = ${balance:.2f}")
            else:
                print(f"{FAIL} Captchaly balance empty (${balance:.2f}) - add funds or add another key")
        elif service == "yescaptcha":
            body = json.dumps({"clientKey": key}).encode("utf-8")
            req = urllib.request.Request(
                "https://api.yescaptcha.com/getBalance",
                data=body,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            if data.get("errorId") == 0:
                balance = int(data.get("balance", 0))
                if balance > 0:
                    print(f"{OK} YesCaptcha balance = {balance} credits")
                else:
                    print(f"{FAIL} YesCaptcha balance empty - add credits or add another key")
            else:
                print(f"{FAIL} YesCaptcha key rejected: {data.get('errorDescription')}")
        else:
            print(f"{INFO} balance check not implemented for service '{service}'")
    except Exception as exc:
        print(f"{WARN} balance check failed: {exc}")

    try:
        print(f"{INFO} detecting live owobot hCaptcha sitekey...")
        request = urllib.request.Request(
            "https://owobot.com/captcha",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        with urllib.request.urlopen(request, timeout=20) as resp:
            html = resp.read().decode("utf-8", "ignore")
        # Same patterns as modules/web_solver.py SITEKEY_PATTERNS (keep in sync)
        found = None
        for pattern in SITEKEY_PATTERNS:
            match = re.search(pattern, html)
            if match:
                found = match.group(1)
                break
        if found:
            print(f"{OK} live sitekey = {found} (auto-detected at solve time)")
        else:
            print(f"{WARN} could not read sitekey from the page - fallback key will be used")
    except Exception as exc:
        print(f"{WARN} sitekey detection failed: {exc}")


def check_config():
    print()
    print(line("="))
    print("4) SECURITY CONFIG")
    print(line("="))
    settings = load_settings()
    security = settings.get("security", {})
    print(f"{INFO} security.enabled = {security.get('enabled', True)}")
    accounts_path = os.path.join(BASE_DIR, "config", "accounts.json")
    try:
        with open(accounts_path, "r", encoding="utf-8") as handle:
            accounts = json.load(handle).get("accounts", [])
        active = [a for a in accounts if a.get("enabled", True)]
        print(f"{OK} {len(active)}/{len(accounts)} account(s) enabled")
    except Exception as exc:
        print(f"{WARN} accounts.json unreadable: {exc}")


def main():
    online = "--online" in sys.argv
    print()
    print("  blue-toolkit · captcha doctor   (made by blue)")
    print(line("="))
    missing = check_dependencies()
    solver = check_engines() if not missing else None
    check_hcaptcha_config(online=online)
    check_config()
    print()
    print(line("="))
    if missing:
        print(f"{FAIL} install missing packages first: pip install {' '.join(missing)}")
    elif solver is not None:
        print(f"{OK} captcha stack ready")
    print(line("="))
    print()


if __name__ == "__main__":
    main()
