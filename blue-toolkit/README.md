<div align="center">

  <img src="./dashboard/static/assets/neuralogo.png" alt="blue-toolkit" height="120">

  # BLUE TOOLKIT

  **Advanced OwO automation with a luxury web dashboard**
  **made by blue**

  <img src="https://img.shields.io/badge/blue--toolkit-v1.0.0-3b82f6?style=for-the-badge&logo=discord&logoColor=white" />
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white" />
  <img src="https://img.shields.io/badge/Captcha-100%25%20Auto-22d3ee?style=for-the-badge" />
  <img src="https://img.shields.io/badge/License-GPLv3-34d399?style=for-the-badge" />

</div>

---

> [!IMPORTANT]
> Selfbots break Discord ToS and OwO rules. Use only on private servers, at your own risk.
> **blue-toolkit is a fork of [NeuraSelf-UwU](https://github.com/routo-loop/neura-self) by Routo** — original credit and GPLv3 license are kept (see `LICENSE`).

## What is blue-toolkit?

**blue-toolkit** is a full OwO automation suite with a modern glass dashboard: multi-account grinding, quests, gambling, huntbot, gems, proxies, live logs, per-account settings and a **captcha engine that actually solves captchas** — image "letterword" captchas *and* hCaptcha link captchas.

---

## ✨ Captcha Engine (fully rebuilt)

The old stack failed silently. blue-toolkit replaces it with a **cascade + consensus** design:

| Layer | What it does |
| --- | --- |
| **Template engine** | Pixel-exact match of OwO's official glyph masks → **100% accurate** on real letterword captchas, needs no model and no GPU |
| **Fuzzy engine** | Scale / JPEG / recolour tolerant matcher (normalised 18×18 glyph comparison) for rescaled captchas |
| **ONNX engine** | Local YOLO letter model with IoU de-duplication, 3 confidence passes × 2 scales + autocontrast pass |
| **Consensus vote** | Every engine votes, answers with the right letter count win; alternate answers are retried automatically if OwO re-sends the same image |
| **hCaptcha path** | Live **sitekey auto-detection**, fresh OAuth session per attempt, 3 retries with backoff, automatic failover across all configured services (Captchaly → YesCaptcha → NopeCHA → AntiCaptcha) |
| **Manual fallback** | Dashboard alert + captcha link queue if every engine fails, so a strike is never silent |

Verify it any time:

```bash
venv/bin/python captcha_doctor.py            # offline engine accuracy test
venv/bin/python captcha_doctor.py --online   # + API key balance & live sitekey
```

---

## 🚀 Install (1 command)

```bash
curl -fsSL https://raw.githubusercontent.com/alaxaishere-cmyk/blue-toolkit/main/install_blue_toolkit.sh | bash
```

or from a downloaded folder:

```bash
bash install_blue_toolkit.sh
```

The installer:

1. installs `git`, `python3`, `python3-venv` on any distro
2. clones / updates blue-toolkit **keeping your `config/` and `data/`**
   - **auto-import**: if an old NeuraSelf install is found (`~/neuraself`, `/root/neuraself`, `/home/noir/neuraself`, `~/neura-self`) it imports `accounts.json`, `auth.json`, `proxies.json`, `settings.json` (API keys!) and `data/` automatically
3. builds a venv and installs `numpy`, `pillow`, `onnxruntime` (captcha engines)
4. runs the captcha doctor so you can see the solver working
5. starts a **systemd service** (`blue-toolkit`) or falls back to `nohup`

Dashboard: `http://<vps-ip>:8000` — user `admin`, password in `config/auth.json`.

---

## 🖥️ Dashboard

* **Accounts** — add / edit / remove Discord tokens, channels and per-account settings
* **Dashboard** — live grind stats, charts, cooldowns and security status
* **Configuration** — every cog toggle, cooldown and priority (save to one or all accounts)
* **Proxies** — add, test and auto-assign proxies per account
* **Security** — captcha services & keys, balance widget, webhook alerts
* **History / Terminal** — grind history and live logs

New in this fork: blue glass theme, smoother motion, gradient branding, better contrast and focus states on every form control.

---

## ⚙️ Commands

```bash
systemctl start blue-toolkit      # start
systemctl stop blue-toolkit       # stop
systemctl restart blue-toolkit    # restart
journalctl -u blue-toolkit -f     # live logs
venv/bin/python neura.py          # run in foreground
venv/bin/python neura_setup.py    # interactive setup menu
```

---

## 🧩 Project layout

```
blue-toolkit/
├── neura.py                 entry point (bot + dashboard)
├── neura_setup.py           interactive setup / repair
├── captcha_doctor.py        captcha health check (new)
├── install_blue_toolkit.sh  1-command installer (new)
├── cogs/                    commands (grinding, quests, security, cowoncy_ops)
├── modules/
│   ├── captcha_solver.py    multi-engine letterword solver (rebuilt)
│   ├── nhuntbotsolver.py    glyph templates + fuzzy matcher (new)
│   ├── web_solver.py        hCaptcha solver, sitekey auto-detect (rebuilt)
│   ├── cowoncy_ops.py       cash/give parsing + transfer planning (pure helpers)
│   ├── captcha_gate.py      provider order, low-credit floor, auto-pause (pure)
│   └── services/            captchaly / yescaptcha / nopecha / anticaptcha
├── dashboard/               Flask UI (templates, css, js)
├── models/best.onnx         local letter model
└── tests/                   captcha + cowoncy_ops unit tests
```

---

### 📥 Remote cowoncy ops (panel queue)

The panel (`/root/automation`) cannot share asyncio objects with the engine, so
`cogs/cowoncy_ops.py` watches a file queue instead of opening a port:

```
data/remote/<id>.req.json      panel writes  {action: "cash" | "give", ...}
data/remote/<id>.claimed       this cog takes it
data/remote/<id>.res.json      engine writes {ok, accounts | results, moved_total}
```

`action: "info"` returns each account's real give `channel_id` + `guild_id`;
`action: "cash"` sends `owo cash` from every account.

`action: "give"` accepts `guild_id` + `channel_id` from the panel and uses
**that** channel (not the account's own grind channel): this is the channel
where the operator typed `!give`, so `owo give <@target> <amount>` lands exactly
there for every planned step (`give cmd-channel-1` marker). `send_message()`
returning `False` is now reported as `send_failed` (the account is not in that
server / lacks Send Messages) instead of a silent no-op. The step then
**clicks OwO's ✅ Confirm**
because the 2026 flow asks for a confirmation before moving cowoncy. The prompt
is a **Components V2** message (`container` → `text_display` + `action_row`), so
`message.components` is empty and the button lives only in the raw payload: the
cog listens on `on_socket_raw_receive`, parses it with `parse_v2_message`, and
clicks through `bot.interactions.click_button_raw` (one retry after 1.2 s, then
`click_button` / `button.click` fallbacks). If the socket event was missed
(reconnect, late cog load) it refetches the channel's last 8 messages over HTTP
(`http.logs_from`) and clicks the freshest prompt. Log lines
`[REMOTE] give confirm (<uid>): clicked/raw [custom_id]`,
`[REMOTE] confirm prompt fetched (<uid>) msg=…` and `confirm engine v2-poll-4, report reply-poll-3`
show which path ran.

Confirm ab **gateway + HTTP dono** se aata hai: `_confirm_give` har 1.5 s par
`http.logs_from(channel, 12)` bhi dekhta hai (event miss ho jaye to bhi prompt
mile), finder tolerant hai (label/custom_id me `confirm|yes`, warna give-prompt
par koi bhi non-cancel button), aur click fail par fresh prompt lekar 3 attempts
hote hain. Confirm na hone par step `unconfirmed` hai (kabhi `ok` nahi) aur
balance-delta verification sirf exact amount par lagti hai — isliye hunt/reward
ka 15-20 ka farak "moved 15" ban kar card par nahi aata.

OwO ka catch-all error (*"there was an error sending cowoncy! Please try
again later."*) ab `owo_error` state hai — engine ek safe auto-retry (20 s) karta
hai jab balance na kata ho, aur phir bhi fail ho to report sach bolti hai
(`moved` khaali). OwO ka asli success text (*"sent **100 cowoncy** to ..."*) bhi
ab parse hota hai.

Debugging: `data/engine.log` (har `bot.log()` line, 5 MB rotate) aur
`data/give_debug.jsonl` (give ke ±120 s me OwO ke button payloads ka dump —
custom_id/label/type). When OwO answers *"cannot find that user"* the step is
reported as `no_user` (card 🚷) instead of a generic refusal — that means the
target is not in the server where `owo give` was sent (no invite step anymore). After the click the success reply is polled for up to
15 s (`GIVE_REPLY_WAIT`), and the account is asked for a fresh `owo cash` so
`state.account_stats.current_cash` is not stale — that is why the give card shows
the real amount (`moved 100 · confirm:clicked · via reply|balance`) instead of
`moved 0 / balance same`. Marker: `report reply-poll-2` in the startup log. Each transfer is verified from OwO's reply (balance-delta
fallback), with 8 s between accounts. Results are written back atomically, so
a restart mid-run never leaves a half-written file.

---

## 🔑 Captcha provider gate (Captchaly ⇄ YesCaptcha)

`modules/captcha_gate.py` decides *who* solves and *when to stop paying*:

* `provider_order` (default `captchaly, yescaptcha`) — each solve goes to the
  first provider that can pay; if it runs out, the next one takes over.
* `min_credits` (default `2`) — a provider is paused once only that many solves
  are left (`captchaly 0.10`, `yescaptcha 30` credits per solve).
* **Both providers out** → `bot.paused = True`, `bot.pause_reason = "credits"`
  and `data/captcha_pause.json` written, so the panel shows a red “AUTO-PAUSED”.
  A 5-minute gate loop lifts that pause automatically as soon as a provider is
  topped up (a pause set by the verify guard is never touched).
* **No captcha, no spend:** if click-verify reports `no_challenge` /
  `no_captcha_token`, paid services are not called at all.

Configure from Discord (`/apikey`) — the panel writes the three new fields into
`config/settings.json`, and the solver reloads settings when the file changes.

---

## 🧪 Tests

```bash
venv/bin/python -m unittest discover -s tests -v
```

---

<div align="center">

**blue-toolkit** • **made by blue** • fork of NeuraSelf-UwU by Routo • GPLv3

</div>
