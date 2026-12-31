# ✦ Nexcord Digital Service • Enterprise Cloud Control Suite

> Ye poori detailed guide (Hinglish) hai. Short overview ke liye root `README.md` dekhein.

![Nexcord Digital Service](../assets/nexcord_banner.png)

**Nexcord Digital Service** aapke **Ubuntu / Debian / Docker VPS** par install hota hai aur Discord ke andar ek **Ultra-Luxury Cloud Control Suite** deta hai (bina kisi messy console logs ke):

- **▶ Start**: Click karte hi VPS ke background me aapka runtime instant deploy hota hai.
- **⏹ Stop**: Click karte hi running script aur uske saare child processes turant halt ho jaate hain.
- **↻ Restart**: Cloud node ko cleanly cycle karke fresh start karta hai.
- **🖤 Retina Bento-Glass App Dashboard**: Normal Discord text box ki jagah live **1280×720 Graphical Bento-Glass Dashboard** (`CLOUD RUNTIME`, live `Active IDs` counter, `CAPTCHALY VAULT`, circular `CPU` & `MEMORY` gauges, aur champagne-gold glass finish)!
- **👤 Discord Account / Token Vault (`/accounts` & `👤 Accounts` Button)**: Seedha Discord se **1 ya 20+ IDs ke Tokens** + Grind Channel IDs add, toggle (`ON/OFF`), channel update, ya single dead ID remove karein! Naya token dalte hi `accounts.json` update hota hai, us ID ka `settings_<id>.json` active Captchaly API ke saath khud banta hai, aur running node live reload ho jata hai!
- **☁️ 1-Click Free Cloud Backup & 5-Second VPS Migration (`/backup` & `/restore`)**: VPS provider change karte waqt zero data loss! Bot har change par aapke **Private Discord DM** me automatic `nexcord_backup_*.zip` bhejta hai (aur `/backup` se kabhi bhi le sakte hain). Naye VPS pe bas 1-line install command chalayein (jo khali VPS par NeuraSelf bhi khud install kar deta hai!) aur Discord DM me backup par **`!restore` reply** kar dein (ya `/restore` me zip upload karein) — 5 second me saari IDs, Channels, APIs aur Settings wapas live!
- **♾️ Unlimited Captchaly API Vault + Auto-Remove `$0.00` Keys**: `/panel` ke **`🔑 API Keys`** button (ya `/apikey`) se **jitni marzi (Unlimited — 10, 50, 100+) API keys** save karein! Bot **har 1 minute me** active API ke credits check karta hai — jaise hi kisi API ka balance khatam (`$0.00`) hota hai, woh key **apne aap remove ho jati hai** aur agli funded API key saare `settings*.json` files + running accounts me lag jati hai! *(No accidental `Clear All` button, aur bot update karne par bhi saari saved IDs & APIs 100% safe rehti hain!)*
- **⚡ Nexcord Smart-Pilot (`n` + `Enter`)**: Setup ke dauran jitni bhi baar `[y/n]` ya `yes/no` aayega bot **`n` + Enter** dabayega, aur baaki har prompt par **direct `Enter`** dabayega.
- **📩 Captcha Solve → Instant DM Alert**: Jaise hi node koi **image captcha** solve kare ya **hCaptcha/link verify** ho jaye, bot turant aapko **private DM** bhejta hai — solved answer, node name, aur total solves ke saath. **Har ek solve = exactly ek DM** (duplicate/spam nahi). Test ke liye `/captchadm test`, on/off ke liye `/captchadm on` / `/captchadm off`.
- **🛡️ Verify Guard (`/verifyguard`)**: OwO ka **"are you a real human?"** challenge (link + hCaptcha) ab **automatic** — zero-width characters ke saath aane wala message bhi detect hota hai (dono wording: *are you a real human?* aur *Please complete your captcha … (2/5)*), Captchaly se hCaptcha solve hota hai, **har 25 sec retry** chalta hai (9 min ka hard time-box, OwO ka 10 min window kabhi cross nahi hota), aur grind **kabhi stop nahi** hota. Har stage par aapko DM: `⚠️ detected` → `✅ verified` (ya `❗ still unsolved` + link agar 3 min me na ho, `⛔ ban` notice bhi). Slash: `/verifyguard status|on|off|test|auto off`.
- **🖱️ Click-verify (naya OwO flow, ₹0)**: OwO ne hCaptcha hata diya — ab verify page par sirf **"I have verified that you're a human!"** button + ek challenge id hota hai. `modules/owo_verify.py` wahi karta hai: Discord OAuth se session → challenge id → verify API. **Instant (~2s), koi captcha service/paisa nahi.** Purana hCaptcha flow fallback ke roop me bacha hai (`owo_click_verify: false` karke off kar sakte ho).
- **🔗 Asli endpoints (live bundle se confirmed)**: login (Discord OAuth) → `GET /api/util/get-user/<id>` (`captcha.active` + `captcha.uuid`) → free try `POST /api/captcha/verify {"token": uuid}` → warna **Captchaly hCaptcha token** (pooled keys) → wahi `POST /api/captcha/verify {"token": …}` **cookies ke saath** (`withCredentials`). Yahi wo combination hai jo pehle kabhi nahi bana tha — isliye solve kabhi pass nahi hota tha.
- **✅ Page URL fix (live-proven)**: Captchaly ko `https://owobot.com/captcha` bhejna zaroori hai — root URL (`https://owobot.com`) par hCaptcha **503 "Failed to solve the captcha"** deta hai. Test: `owobot.com` → 503, `owobot.com/captcha` → **200 + token in 42s ($0.0009)**. Sitekey OwO hardcodes: `a6a1d5ce-612d-472d-8e37-7601408fbc09`. `captcha.active/uuid` sirf **`/api/auth`** me aata hai (public `get-user` me nahi). Discord `Authorization` header owobot par nahi bhejna (browser bhi nahi bhejta).


- **🚦 Retry storm control**: ek saath max `max_concurrent_solves` (default 2) solves — shared slot file se, plus `solve_jitter_sec` jitter. 8-10 accounts ek saath aayein to bhi OwO par hammering nahi.
- **🧪 `/verifyguard diag`**: ek command me OwO login/callback/page/challenge/endpoints ka report (koi guess-work nahi).
- **🔍 Durable error events**: har failure ka exact reason (`no_challenge`, `auth_unauthorized`, `oauth_500`, `verify_failed`, `keys_exhausted`) feed me likha jata hai (logger dedupe se nahi khota) aur DM me plain-language hint ke saath aata hai. Retry-proof reasons par guard 9 min waste nahi karta — 2 attempts ke baad seedha "manual click karo" DM.
- **🛡️ OAuth 429 hardening (Dec 2026 incident fix)**: Discord `/oauth2/authorize` par 429 aane par pehle har attempt (25s × 9 accounts) naya authorize bhejta tha → block gehri hoti gayi. Ab: **per-account cookie cache** (`data/owo_cookies.json`, uid key, 6h TTL, chmod 600) — OAuth **sirf 1 baar**, baaki solves cookie se; **fleet login lock** (`data/owo_oauth.lock`) — ek waqt me sirf 1 account authorize karta hai; **fleet cooldown** (`data/owo_oauth_cooldown.json`) — `Retry-After`/`X-RateLimit-Reset-After`/JSON `retry_after` respect, 240s → 480s → 960s (max 1800s), active hone par koi login request bahar nahi jati; **session warmup** (stagger 20s, har 900s) — challenge aane se pehle hi session ready; **free click-first path** — button-only id verify pehle, paid captcha baad me. Live session files backup ZIP me nahi jate.
- **🍪 Cookie session support**: `config/verifyguard.json` me `"owo_cookie": "connect.sid=..."` daal do to browser wala logged-in session VPS use kar sakta hai (OAuth block hone par backup).

- **🔑 Unlimited Captchaly keys**: `config/captchaly_keys.json` me jitni free keys daaloge (panel → 🔑 API Keys), sab ek pool ban jati hain. Ek key ka balance khatam (402) → **usi challenge par turant agli key**, koi restart/retry waste nahi. Saari keys khatam → `💰 Keys khatam` DM (10 min me ek hi baar) aur `/verifyguard` me live balance + active key ka email. Rotation controller ↔ NeuraSelf shared file se hota hai, isliye dono side hamesha same key par rehte hain.
- **♻️ Auto-start watchdog**: bot restart hone par grind khud chalu ho jata hai (`AUTO_START=1`, default on) aur target process mar jaye to 30 sec me wapas uthaya jata hai (3 fail par DM alert). Manual Stop dabane par auto-start band rehta hai.

- **💰 OwO Cowoncy Transfer Logs (`/owologs`)**: `/owologs set #logs` karte hi us channel me **har OwO transfer** ka live embed aata hai — 📤 bheja, 📥 mila, 🔁 internal, 👀 doosre members. Kaun → kisko, kitna, kis channel se, kab. `/owologs mode mine` se sirf apne accounts ki transfers, `/owologs test` se test embed, `/owologs off` se band. Setting backup me bhi save hoti hai.
- **⚡ Instant Captcha Solver (fast path)**: Image captcha ab **~3–10× tez** — exact glyph match milte hi turant answer (ONNX ke 7 redundant passes skip), ORT session 4 threads + warmup, aur keep-alive HTTP (TLS handshake bacha). Speed knob: `.env` me `CAPTCHA_FAST_PATH=0` daal do to purana exhaustive cascade wapas. Accuracy same (20/20 test).
- **◈ Symmetrical Live Telemetry**: Panel par live **Status**, **Session Uptime**, **Captchaly Balance**, **Processor**, **Memory**, aur **Runtime PID** dikhta hai.

---

###### 🛡 Verify Guard v2 — proof-based solving
- **HTTP 200 ≠ solved**: after `POST /api/captcha/verify` the guard re-reads `/api/auth`; if `captcha.active` is still set it retries with `{"uuid", "token"}`, otherwise reports `not_cleared` (no more false "✅ Verified" DMs).
- **Self-heal**: a challenge arriving while `enabled:false` auto-flips the flag back on (`selfheal: true`) and alerts the operator.
- **Strike tracking**: OwO's `Captchas failed to solve within 10 minutes: ❌❌▫️` is parsed into a per-account counter (`config/verifyguard_strikes.json`); at 2/3 the controller sends a 🚨 ban-risk DM.
- New events: `guard_off`, `strikes`, reason `not_cleared`.

###### 🛡 Verify Guard v3 — OAuth-free solving, no duplicate DMs
- **Cookie paste = zero OAuth**: `python owo_cookie_tool.py --list` shows every account + its Discord id, `python owo_cookie_tool.py bluex_001 "connect.sid=…; …"` stores the owobot session in `data/owo_cookies.json` (chmod 600, 6 h TTL). While a cached cookie is valid the solver never calls `discord.com/oauth2/authorize`, so a 429 on that route can no longer break captcha solving. `--check` shows the TTL, `--clear <account>` forgets one.
- **One ban notice = one DM**: OwO posts a single `☠ | <name>! You have been banned …` line that *every* client sees. The guard now parses the victim (`parse_ban_victim`), ignores notices that name a different account, and remembers the Discord message id in `data/verify_seen.json` (cross-process, 24 h) so restarts can't re-send them.
- **Auto-pause instead of feeding the fire**: at OwO's last warning (`5/5`) — and on a ban notice — that account is paused for `warning_pause_sec` (default 6 h) in `data/verifyguard_pause.json`. `send_message()` checks the pause (30 s cache) so **no grind command is sent**, while the captcha solver keeps working (solving is what lowers the counter). New feed event: `paused`.
- **No metronome**: accounts start with `BLUE_START_STAGGER="6,18"` seconds of jitter (was 2.5–4.5 s) and every account gets its own `2.2 + rand(0…1.8) s` command interval, so 9 accounts never fire on the same beat.
- **Panel cookie vault**: `🍪 Cookie` button on the control panel (and `/verifyguard action:cookie`) opens a modal — account + cookie paste → harness probes `owobot.com/api/auth` before saving, a dead cookie is **rolled back** instead of being stored. `/verifyguard action:cookies` lists every account with its 6 h TTL, `action:cookieclear value:<name>` removes one. `owo_cookies.py` holds the logic (unit-tested, no Discord).
- New config keys: `ban_dedupe`, `ban_dedupe_sec`, `pause_on_warning_max`, `warning_pause_sec`.
- **Cookie expiry DM (Accept / Reject)**: owner gets one DM per account when its cookie has **30 min** left (or has just expired / was never saved). Buttons: **✅ Accept** → that account keeps grinding via the old OAuth route (429 possible), **⏸ Reject** → that account's grind pauses 24 h in `data/verifyguard_pause.json` while the others keep running, **🔁 Naya cookie** → paste modal (clears the decision + pause). The choice lands in `data/owo_cookie_policy.json`, which the guard reads (`auto|oauth|stop`, expires after 12 h so a forgotten decision can't silence an account forever). Max 3 DMs per 5-min cycle, one DM per cookie generation + a 3 h reminder. Env: `COOKIE_WATCH_SEC` (`300`), `COOKIE_PROMPT_TTL_SEC` (`1800`).

###### 🛡 Verify Guard v4 — provider-aware solving, V2 detection, instant DM
- **Captchaly pool khaali ≠ solving band**: guard ab `_providers_available()` se **saare configured providers** dekhta hai. Captchaly pool dry ho par YesCaptcha (ya koi bhi paid key) lagi ho → `keys_exhausted` emit **nahi** hota, seedha us provider se solve hota hai. `keys_exhausted` ab sirf tab aata hai jab **har** provider dry ho, aur event me provider list bhi jaati hai. Marker: `[GUARD] verify guard ready (providers-1)`.
- **YesCaptcha page URL fix**: `YesCaptchaService.solve_hcaptcha(retries, page_url=…)` — task me `websiteURL` ab asli challenge page (`https://owobot.com/captcha/<id>`) jata hai, hardcoded root nahi. hCaptcha token page se bandha hota hai, isliye root bhejne par solve hoke bhi `Verification rejected` aata tha. Balance/key errors ab `insufficient` / `invalid_key` me map hote hain taaki provider gate switch kar sake.
- **Components V2 detection**: naya `on_socket_raw_receive` listener `parse_v2_message` se `container`/`text_display` ka text aur button URLs nikaal kar wahi detection pipeline chalata hai — OwO ka V2 prompt (jahan `message.content` + `message.components` dono khaali hote hain) ab miss nahi hota. `on_message` aur raw dono ek hi `_handle_prompt()` use karte hain.
- **Arrival = instant DM**: `detected` event me `providers` + `guard` marker jaata hai, DM me provider line dikhti hai. Panel feed ko restart ke baad bhi **pichhle 10 minute** se replay karta hai (pehle startup par feed skip ho jata tha), isliye bot restart hone par bhi challenge ka alert miss nahi hota.
- **▶ Start preflight**: Start dabane se pehle `TARGET_COMMAND` ka `cd <dir>`, `neura.py`, engine venv aur bot token check hote hain. Kuch missing ho to **"Engine Setup Adhura"** card exact wajah batata hai (pehle Start chupchaap kuch nahi karta tha); process turant mar jaye to uska last output bhi dikhta hai.


## ⏱ `/uptime` card + engine rebrand
- `/uptime` (or `!uptime`) → pink×blue card: **current session** (days/hours/minutes/seconds), since-when, **total online**, **sessions**, **PID**, and a **7-day** dot bar with uptime %.
- `data/uptime_stats.json` is ticked every 30 s by the watchdog, so totals survive restarts; gaps > 30 min (host suspend) are clamped instead of fake-counted.
- `ENGINE_BRAND=Blueodes` — the user-facing engine name in the panel (was "neuraself"). Paths (`/root/neuraself`), the `neuraself-bot` unit and module names intentionally keep their names.

## 🎀 Banner panel (pink × blue)
- `PANEL_STYLE=banner` (default) → simple stat banner: **Accounts · API Credits · CPU · RAM** + runtime/guard strip.
- `PANEL_THEME` → `abyss` (deep navy + dark header banner, default), `aurora` (dark lilac glass), `candy` (light pastel), `neon` (near-black glow); `/theme <name>` switches live and persists to `.env`, `/theme classic` brings back the gold bento dashboard.
- Frosted-glass cards (blurred backdrop + tint + gloss + pink→blue gradient border), vector icons (no emoji fonts needed), 2× supersampling, ~150 ms render.
- Preview PNGs: `assets/previews/panel_{abyss,aurora,candy,neon}.png`, `/uptime` card → `assets/previews/panel_uptime.png`.

## 👑 Owner-only access (v1.4)
- `OWNER_IDS` (default: the two project owners) — **only** these accounts + the Discord *application* owner can run commands, press panel buttons or use DMs.
- Global gates: `tree.interaction_check` (every slash/hybrid command) + `Bot.add_check` (every prefix command) — a new command can never forget the check.
- Guild admins/owners are **no longer** implicitly trusted (old behaviour); `STRICT_OWNER_ONLY=false` restores it.
- Only `OWNER_IDS` / `ALLOWED_USER_IDS` get control. The Discord **app owner + team members** are *not* trusted unless `ALLOW_APP_OWNER=true` (default off, and every such grant is written to `data/access_denied.jsonl` as `granted_via=app_owner_or_team`).
- Unauthorized attempts → premium **ACCESS DENIED — OWNER-ONLY NODE** card (ephemeral), written to `data/access_denied.jsonl`, and owners get a rate-limited DM.
- Bot added to a non-owner server → inviter gets the denial card by DM, owners get an alert, optional `AUTO_LEAVE_UNAUTHORIZED=true` removes the bot after 10s.
- `/owners` → authorized IDs + security posture + `/owners log` → last 10 denied attempts.

## 🚀 Step 1: Discord Bot Token Kaise Banayein (1 Minute)

1. [Discord Developer Portal](https://discord.com/developers/applications) kholiye aur **New Application** (`Nexcord Digital Service`) banayein.
2. Left menu me **Bot** tab par jaayein:
   - **Reset Token** click karke apna **Bot Token** copy kar lein.
   - *(Optional)* Niche scroll karke **Message Content Intent** ON kar dein (taaki `!panel` bhi kaam kare; `/panel` slash command iske bina bhi kaam karta hai).
3. Left menu me **OAuth2 -> URL Generator** par jaayein:
   - **Scopes**: `bot` aur `applications.commands` tick karein.
   - **Bot Permissions**: `Send Messages`, `Embed Links`, `Attach Files`, `Read Message History`, `Change Nickname` tick karein.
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
Apna **Bot Token** paste karke Enter dabate hi bot **apna naam & logo automatically `Nexcord Digital Service` set karke 24/7 background me start ho jayega!** (Aur agar aap update kar rahe hain to purana token automatically reuse ho jayega).

---

## 🎮 Step 3: Discord Se Kaise Control Karein

Apne Discord server ke kisi bhi channel me type karein:

- `/panel` *(ya `@Nexcord Digital Service` mention karein)* — **Nexcord Cloud Control Suite** khul jayega!
- **▶ Start** — Cloud node deploy ho jayega aur saare prompts background me auto-handle ho jayenge.
- **⏹ Stop** — Running cloud node turant halt ho jayega.
- **↻ Restart** — Running node ko cleanly reboot karke fresh start karega.

### Commands
| Command | Kaam |
|---|---|
| `/panel` or `!panel` | Live Graphical **Nexcord Digital Service** Bento Dashboard (`Start` · `Stop` · `Restart` · `Accounts` · `API Keys`) |
| `/accounts` or `!accounts` | **Discord ID / Token Vault** — bulk tokens add karein, channels set karein, ID ON/OFF ya remove karein |
| `/verifyguard` or `!verifyguard` | OwO real-human guard: `status`, `on`, `off`, `test`, `auto off` |
| `/owologs` or `!owologs` | OwO cowoncy transfer logs: `set #channel`, `off`, `status`, `test`, `mode all|mine` |
| `/captchadm` or `!captchadm` | Captcha-DM notifier ka status / `on` / `off` / `test` DM |
| `/apikey` or `!apikey` | **Unlimited Captchaly API Vault** dikhata hai, unlimited keys add karta hai & `$0.00` keys auto-remove karta hai |
| `/backup` or `!backup` | Saari IDs, Channels, API Keys & Settings ka portable `.zip` backup Private DM me bhejta hai |
| `/restore` or `!restore` | Naye VPS par `.zip` upload karke (ya DM me backup pe `!restore` reply karke) 5s me poora data restore karta hai |
| `/start` or `!start` | Seedha cloud instance start karta hai |
| `/stop` or `!stop` | Running cloud instance turant stop karta hai |
| `/status` or `!status` | Current live telemetry aur dashboard dikhata hai |
| `/stock` or `!stock` | **Cowoncy Stock** — saare accounts ka total ek card me. `live:True` ya card ka **🔄 Refresh** = har account se fresh `owo cash` |
| `/give` or `!give` | **Cowoncy Give** (admin only) — `!give 500000 @user` = turant transfer. Jis channel me command chali, **wahi channel** use hota hai; koi Execute button, invite link ya target token nahi chahiye |


### 🔑 `/apikey` — Captchaly + YesCaptcha (auto switch + auto pause)

```
/apikey        → dono providers ek card me (keys, live balance, order, pause state)
```
Buttons: **➕ Add Unlimited Keys** (Captchaly) · **🔄 Refresh Balances** · **🔑 YesCaptcha Keys** · **🔀 Switch Order** · **🛟 Min Credits**

- Ek provider ke credits khatam → solve **automatically doosre provider** se (order badal sakte ho).
- Har provider me **`Min Credits` (default 2) solve bache** → us provider par naye solve nahi bheje jate.
- **Dono** khatam → engine **auto-pause** (`⏸`, grind ruk jata hai) aur card red ho jata hai.
- Top-up karke **🔄 Refresh** → auto-resume, grind wapas chalu.
- Captcha **pehle check** hota hai: asli challenge nahi mila (`no_challenge`) to paid solve **skip** — ek credit bhi kharch nahi.
- Settings sirf 3 naye field: `provider_order`, `min_credits`, `yescaptcha_api_keys`. Captchaly ka purana vault/pool waisa hi hai.
- **🔑 API Keys** button pehle provider chunne ko kehta hai (Captchaly `CP_...` ya YesCaptcha `clientKey`) — galat vault me daali key ka saaf hint aata hai, chupchap discard nahi hoti.
- YesCaptcha key **har** settings file me sync hoti hai (`settings.json` + `settings_<uid>.json`), warna per-account file nayi key ko mask kar deti thi. `settings.json` missing ho to khud ban jati hai.
- Key add karte hi running node **reload** ho jata hai — engine restart ki zaroorat nahi.

### 🩺 `!diag` — sach wala self-check
- `/diag` (ya `!diag`) batata hai: engine dir + `config/` hai ya nahi, settings files count, `.env` me token lines (duplicate flag), owners, strict mode, active solver + order + `min_credits`, YesCaptcha key settings me SET/EMPTY, Captchaly keys/$balance/floor, engine running.
- Read-only — kuch likhta nahi. Pehle kai messages me "`!diag` se check karo" likha tha jabki wo command exist hi nahi karta tha; ab hai.

### 🔑 Multi-key rotation (dono providers)
- **Captchaly**: keys pool (`config/captchaly_keys.json`) — key khatam → **usi challenge** par agli key, saari khatam to provider failover.
- **YesCaptcha**: `yescaptcha_api_key` + `yescaptcha_api_keys` list par loop (`web_solver._auto_verify_yescaptcha`) — `insufficient`/`invalid_key` par key **exhausted** mark hoti hai (`config/yescaptcha_key_state.json`), agli key turant try hoti hai, jeetne wali key `settings.json` me active likh di jaati hai.
- Panel vault bhi engine ki exhausted list absorb karta hai, isliye card/`!diag` me dead keys "exhausted" dikhti hain.
- Provider-level pause/switch abhi bhi `min_credits` floor + `provider_order` se chalta hai.

### 🔀 Auto provider switch
- Jab panel me naya **YesCaptcha** key add hota hai aur Captchaly ka balance floor (`0.10 × min_credits`) se neeche hai, panel khud `service` = `yescaptcha` set kar deta hai (global + per-account settings), taaki engine khaali provider par captcha fail na karta rahe.
- Settings sync ab **asli error** dikhata hai (`sync_yescaptcha_report`): engine dir, `config/` state aur per-file error — pehle exception chupchap nigal li jati thi aur bas "settings file update nahi hui" aata tha.

### 👑 Owners
- Default owners: `1556361490456649798`, `696807438820835369`, `1413976491439554631`. `.env` ka `OWNER_IDS` isko **replace** karta hai — isliye wahan saare ids comma se likho.

### 🤖 Panel se Bot Token set karo
- `/panel` par **🤖 Token** button → modal me token paste karo.
- Token pehle Discord REST (`/users/@me`) se **validate** hota hai; invalid hone par save hi nahi hota.
- `.env` me **sirf 1 line** likhi jati hai — duplicate lines / `export` form / `\r` sab hata diye jate hain (yahi `401 Improper token` ka sabse bada karan tha: systemd aakhri duplicate line leta hai).
- Save hone ke baad panel **~5s me auto restart** hota hai (naya token load ho jaye).
- Startup par duplicate lines milne par `journalctl -u neuraself-bot` me warning aati hai.

### 🍪 Cookie TTL (sliding)
- `OWO_COOKIE_MAX_AGE_H` (default **24h**, max 30 din) — kitni der cookie "valid" maani jaye.
- `COOKIE_KEEPALIVE_MIN` (default **60**, `0` = band) — panel har N min cookie ko read-only probe karta hai ("`GET /api/auth`"); pass ho to `saved_at` aage badh jata hai. Cookie tabhi expire hoti hai jab OwO khud reject kare (401/403 → engine OAuth/captcha route le leta hai).

### 💸 `!stock` / `!give` (admin only)

```
!stock                 → last-known balances + TOTAL (turant, 0 network)
!stock live:True       → har account se `owo cash` bhejke fresh figure (~15s)
!give 100 @user        → done (koi button nahi) → result card + DM
```

**Give kaise chalta hai (one-shot)**

```
!give 100 @user   (tumne #general me type kiya)
      ↓  guild + channel = #general hi lock
      ↓  jo account us channel me grind kar raha hai, wo apne token se
         wahan pahunchta hai (pehle se hai to kuch nahi hota)
      ↓  wahi account bolta hai:  owo give 100 @user
      ↓  OwO ka "you are about to give cowoncy" prompt → ✅ Confirm auto-click
      ↓  result card (moved 100 · via reply) + tumhe DM
```

1. **Koi plan-confirm step nahi** — command hi execution hai. Pehle ek plan card aata hai jisme dikhta hai kaunsa account kitna dega; wahi card result se update ho jata hai, aur wahi card tumhare DM me bhi aata hai.
2. **Server + channel = jahan command chali.** Engine ke apne grind channel ka koi role nahi (`give cmd-channel-1`). Request me `guild_id` + `channel_id` jaate hain aur engine wahin `owo give` bhejta hai.
3. **Sirf hamare accounts join karte hain** — jis account ka step hai, wo **apne hi token** se us server me join karta hai (ek hi invite sabke liye reuse hota hai). Target/client ko kuch nahi karna, uska token bhi nahi chahiye; koi invite link DM bhi nahi jata.
   - Membership check pehle **bot token** se, `403` (GUILD_MEMBERS intent off) par **account ke user token** se — verify na ho paye to give block nahi hota, OwO khud jawab deta hai.
4. **Reserve / cap** — har account me `GIVE_RESERVE` (default `1000`) bachta hai, ek command me max `GIVE_MAX_TOTAL` (default `5000000`).
5. **OwO Confirm auto-click (3-layer + HTTP polling)** — prompt Components V2 (`container`) me aata hai jahan `message.components` khali hota hai. Engine ab **gateway event par bharosa nahi karta**: raw JSON (`on_socket_raw_receive` + `parse_v2_message`) **aur** direct HTTP (`http.logs_from`, har 1.5s, 18s tak) — dono se button dhoondh kar `click_button_raw` se ✅ Confirm click hota hai, fail par fresh prompt lekar **3 attempts**. Button finder tolerant hai (label/custom_id me `confirm|yes`, warna give-prompt par non-cancel button) — OwO wording badle to bhi chalta rahe.
6. **Verify + log** — give se pehle aur baad dono baar fresh `owo cash`, OwO reply 15s tak poll, phir `data/give_log.jsonl`.
7. **Sach par kabhi block nahi, aur jhootha success bhi nahi** — states: `no_user` (target us server me nahi), `insufficient` (OwO: not enough cowoncy), `send_failed` (account us channel me nahi / permission nahi), aur **`unconfirmed`**: confirm click na hua ho aur OwO ka reply bhi na aaya ho to card par 🖐 *"Confirm click nahi hua — cowoncy transfer NAHI hua"* aata hai. Balance-delta verification ab sirf tab jab delta **exactly** amount ho (hunt/reward ka 15-20 ka farak success nahi banega).
   - **`owo_error`**: OwO ka *"there was an error sending cowoncy! Please try again later."* (OwO ke andar exception) → paisa gaya hi nahi. Bot **ek auto-retry** karta hai (20s baad) — par sirf tab jab balance bilkul na kata ho, isliye double-spend ka risk nahi. Dono baar fail → 💥 card with fix steps (target se `owo daily` chalwao / OwO DM allow / doosra target).
   - Debug ke liye: har give ke ±120s me OwO ke saare button payloads `data/give_debug.jsonl` me dump hote hain (custom_id, labels, component types) — agli baar guess nahi.
   - Engine ka poora log ab `data/engine.log` me bhi jata hai (5 MB rotate) — journal me engine output nahi aata kyunki wo panel ke PTY ke andar chalta hai.
8. **Marker** — engine load hone par: `[REMOTE] cowoncy ops ready (confirm engine v2-poll-4, report reply-poll-3, join info-1, give cmd-channel-1)`.

`.env` knobs (optional):

```bash
GIVE_RESERVE=1000
GIVE_MAX_TOTAL=5000000
GIVE_MIN=10
GIVE_TIMEOUT_SEC=900        # panel engine ka jawab kitni der tak wait kare
OWO_COOKIE_MAX_AGE_H=24     # OwO cookie kitni der valid maani jaye (sliding TTL)
COOKIE_KEEPALIVE_MIN=60     # har N min cookie probe + touch (0 = band)
```

> ⚠️ Ek hi target ko bahut saare accounts se cowoncy bhejna OwO ki nazar me farming lagta hai. Chhote amounts, lambe gaps rakhein — ban ka risk aapke accounts par hai.

---

## ⚙️ Useful VPS Service Commands

Agar aapko VPS par bot service check ya restart karni ho:

```bash
# Systemd VPS par status / logs
sudo systemctl status neuraself-bot
sudo journalctl -u neuraself-bot -f

# Container / Docker VPS par live logs
tail -f ~/automation/bot.log
```

> **Security Note:** Sirf **Discord Bot Owner** (jisne bot banaya hai) aur `.env` ke `ALLOWED_USER_IDS` me diye gaye users hi Start/Stop/Restart buttons use kar sakte hain.

---

## 🧩 blue-toolkit (separate project)

`blue-toolkit/` is the **OwO automation fork (rebranded, made by blue)** with the fully rebuilt captcha engine and glass dashboard. It lives here because this repository is the one wired to the agent session, and it installs completely on its own:

```bash
cd ~ && rm -rf /tmp/blue-src ~/blue-toolkit && git clone --depth 1 https://github.com/alaxaishere-cmyk/automation.git /tmp/blue-src && cp -r /tmp/blue-src/blue-toolkit ~/blue-toolkit && rm -rf /tmp/blue-src && cd ~/blue-toolkit && bash install_blue_toolkit.sh
```

See `blue-toolkit/README.md` for details.
