# 💎 NeuraSelf VIP Cloud • Discord VPS Controller

Ye Discord bot aapke **Ubuntu / Debian VPS** par install hota hai aur Discord ke andar ek **Ultra-Premium Executive Dashboard** deta hai (bina kisi messy console logs ke):

- **▶ Start**: Click karte hi VPS ke background me aapka `neura_setup.py` command run hota hai.
- **⏹ Stop**: Click karte hi running script aur uske saare child processes turant band ho jaate hain.
- **↻ Restart**: Instance ko cleanly reboot karke fresh start karta hai.
- **🤖 Silent Auto-Pilot (`y/n` & `Enter`)**: Setup ke dauran jitni bhi baar (`5-6+` baar) `[y/n]`, `(Y/n)`, `yes/no`, ya `Press Enter` prompts aayenge, bot background me unhe **automatic enter** kar dega.
- **📊 Live Hardware Telemetry**: Panel par live **State**, **Session Uptime**, **CPU Load Bar**, **RAM Usage Bar**, aur **Engine PID** dikhta hai.

---

## 🚀 Step 1: Discord Bot Token Kaise Banayein (1 Minute)

1. [Discord Developer Portal](https://discord.com/developers/applications) kholiye aur **New Application** banayein.
2. Left menu me **Bot** tab par jaayein:
   - **Reset Token** click karke apna **Bot Token** copy kar lein.
   - *(Optional)* Niche scroll karke **Message Content Intent** ON kar dein (taaki `!panel` bhi kaam kare; `/panel` slash command iske bina bhi kaam karta hai).
3. Left menu me **OAuth2 -> URL Generator** par jaayein:
   - **Scopes**: `bot` aur `applications.commands` tick karein.
   - **Bot Permissions**: `Send Messages`, `Embed Links`, `Attach Files`, `Read Message History` tick karein.
   - Generated URL open karke bot ko apne Discord Server me add kar lein.

---

## 💻 Step 2: VPS Par Install / Update Karein (All-in-One 1 Command)

Apne VPS ke SSH terminal me ye **single all-in-one command** copy-paste karke Enter dabayein:

```bash
cd ~ && ([ -f automation/.env ] && cp automation/.env /tmp/.neuraself_bot_env.bak || true) && ([ "$(id -u)" -eq 0 ] && (apt-get update -y && apt-get install -y git) || (sudo apt-get update -y && sudo apt-get install -y git)) && rm -rf automation && git clone https://github.com/alaxaishere-cmyk/automation.git && cd automation && bash install.sh
```

Ye command run hone ke baad (agar pehle se token save nahi hai) sirf **1 prompt** aayega:
```text
👉 Enter your Discord Bot Token:
```
Apna **Bot Token** paste karke Enter dabate hi bot **apne aap 24/7 background me start ho jayega!** (Aur agar aap update kar rahe hain to purana token automatically reuse ho jayega).

---

## 🎮 Step 3: Discord Se Kaise Control Karein

Apne Discord server ke kisi bhi channel me type karein:

- `/panel` *(ya `@YourBot` mention karein)* — **VIP Instance Control Center** khul jayega!
- **▶ Start** — VPS par setup command start ho jayega aur saare `y/n` prompts background me auto-enter ho jayenge.
- **⏹ Stop** — VPS par chal raha process turant band ho jayega.
- **↻ Restart** — Running process ko rok kar dubara fresh start karega.

### Commands
| Command | Kaam |
|---|---|
| `/panel` or `!panel` | Premium Start / Stop / Restart Dashboard bhejta hai |
| `/start` or `!start` | Seedha VPS instance start karta hai |
| `/stop` or `!stop` | Running VPS instance turant stop karta hai |
| `/status` or `!status` | Current live telemetry aur dashboard dikhata hai |

---

## ⚙️ Useful VPS Service Commands

Agar aapko VPS par bot service check ya restart karni ho:

```bash
# Bot ka status check karein
sudo systemctl status neuraself-bot

# Bot ke live logs dekhein
sudo journalctl -u neuraself-bot -f

# Config (.env) edit karne ke baad bot restart karein
sudo systemctl restart neuraself-bot
```

> **Security Note:** Sirf **Discord Bot Owner** (jisne bot banaya hai) aur `.env` ke `ALLOWED_USER_IDS` me diye gaye users hi Start/Stop buttons use kar sakte hain — server ka koi random member aapke VPS ko control nahi kar sakta.
