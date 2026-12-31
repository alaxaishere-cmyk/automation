# Nexcord Digital Service: Discord Control Panel for VPS Bots

![Nexcord Digital Service](assets/nexcord_banner.png)

**Nexcord Digital Service** is a self-hosted Discord control panel for Ubuntu, Debian and Docker VPS servers. Start, stop and restart your bot runtime from Discord, manage accounts and captcha API keys, back up and restore your setup, and keep control limited to owner accounts.

> **Disclaimer:** This is self-hosted software. It is not affiliated with or endorsed by Discord or any other third-party service. You are responsible for following the Terms of Service of every platform you use, and for the risks to your accounts.

---

## Features

- **Discord control panel** (`/panel`): Start, Stop and Restart buttons, plus a live status card.
- **Live dashboard**: runtime status, account count, API credit balance, CPU and RAM.
- **Account vault**: add tokens in bulk, toggle accounts on or off, update channels, remove dead IDs.
- **Captcha API vault**: keep YesCaptcha and Captchaly keys, check balances, and switch providers automatically when one runs out.
- **Backup and restore**: `/backup` sends a portable zip to your DM, and `/restore` loads it on a new VPS.
- **Owner-only access**: only owner IDs can use the panel, and denied attempts are logged.
- **One-line install**: sets up a systemd service and starts the bot in the background.

---

## Quick start

1. **Create a Discord bot.** Open the [Discord Developer Portal](https://discord.com/developers/applications), create an application, and copy the **Bot Token** from the Bot tab. Never share this token.
2. **Invite the bot** using OAuth2 → URL Generator. Select the scopes `bot` and `applications.commands`. Select the permissions Send Messages, Embed Links, Attach Files, Read Message History, and Change Nickname.
3. **Install on your VPS.** Run this single command in your SSH terminal:

```bash
cd ~ && ([ -f automation/.env ] && cp automation/.env /tmp/.neuraself_bot_env.bak || true) && ([ "$(id -u)" -eq 0 ] && (apt-get update -y && apt-get install -y git) || (sudo apt-get update -y && sudo apt-get install -y git)) && rm -rf automation && git clone https://github.com/alaxaishere-cmyk/automation.git && cd automation && bash install.sh
```

4. **Answer the prompts.** Paste your bot token, then your Discord user ID (numbers only).
5. **Open the panel.** In any channel of your server, type `/panel`.

---

## Discord commands

| Command | What it does |
|---|---|
| `/panel` or `!panel` | Opens the control panel with Start, Stop, Restart, Accounts and API Keys |
| `/status` or `!status` | Shows the current live status |
| `/start` or `!start` | Starts the runtime |
| `/stop` or `!stop` | Stops the runtime |
| `/accounts` or `!accounts` | Manages the token vault: add, toggle, channels, remove |
| `/apikey` or `!apikey` | Shows and manages captcha API keys and balances |
| `/backup` or `!backup` | Sends a backup zip (IDs, channels, API keys, settings) to your DM |
| `/restore` or `!restore` | Restores a backup zip on a new VPS |
| `/verifyguard` or `!verifyguard` | Shows and controls the verification guard |
| `/captchadm` or `!captchadm` | Captcha DM notifier: status, on, off, test |
| `/diag` or `!diag` | Read-only self-check of the install, config and solvers |

More detail for every command is in [docs/DETAILED_GUIDE.md](docs/DETAILED_GUIDE.md).

---

## Configuration

Settings live in `.env` on the VPS. The most useful ones:

| Variable | Default | Purpose |
|---|---|---|
| `DISCORD_BOT_TOKEN` | (set by installer) | Bot token. Keep only one line for this variable. |
| `OWNER_IDS` | (set by installer) | Comma-separated Discord user IDs allowed to use the bot |
| `ALLOW_APP_OWNER` | `false` | Lets the Discord application owner and team members in. Off by default. |
| `STRICT_OWNER_ONLY` | `true` | Only owner IDs get control. Guild admins do not. |
| `PANEL_THEME` | `abyss` | Panel look: `abyss`, `aurora`, `candy` or `neon` (use `/theme classic` for the old gold layout) |
| `OWO_COOKIE_MAX_AGE_H` | `24` | How long a session cookie counts as valid (sliding timer) |
| `COOKIE_KEEPALIVE_MIN` | `60` | How often the cookie is checked. `0` turns it off. |

---

## Captcha providers

- Supports **YesCaptcha** and **Captchaly**.
- Set the order with `provider_order`. If one provider runs out of credits, the next one is used.
- Each provider keeps a minimum credit floor (`min_credits`). Below that floor, no new solves are sent to it.
- If both providers run out, the engine pauses until you top up and refresh the balances.

---

## Security

- **Owner-only access.** Only the IDs in `OWNER_IDS` can run commands and press panel buttons.
- **Never share tokens, cookies or API keys** in chat, screenshots or issues. If one leaks, reset it right away.
- **Protect the dashboard.** The engine dashboard listens on **port 8000**. Restrict it with a firewall or reach it through an SSH tunnel. Change the dashboard password after install.
- **Account risk.** Automating user accounts can get them restricted or banned. Start with a few accounts and keep the delays between actions long.

---

## Troubleshooting

- **`401 Improper token`:** The token is invalid, or `.env` has duplicate token lines. Set the token again from the panel's **🤖 Token** button, or run `bash install.sh` again.
- **See live logs:** `sudo journalctl -u neuraself-bot -f`
- **Check the install:** run `/diag` in Discord. It is read-only and changes nothing.

Useful VPS commands:

```bash
sudo systemctl status neuraself-bot
sudo systemctl restart neuraself-bot
sudo journalctl -u neuraself-bot -f
```

---

## Documentation

- [docs/DETAILED_GUIDE.md](docs/DETAILED_GUIDE.md): full detailed guide (Hinglish)
- [blue-toolkit/README.md](blue-toolkit/README.md): the separate `blue-toolkit` engine

---

## License

The `blue-toolkit` engine is licensed under GPL-3.0. See [blue-toolkit/LICENSE](blue-toolkit/LICENSE).
