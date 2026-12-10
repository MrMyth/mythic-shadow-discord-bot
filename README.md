# Mythic Shadow Discord Bot

> A modular, self-hosted Discord bot for community notifications, scheduling, streams, roles, moderation, and The Division 2 tools.

**Version:** `2.0`  
**Language:** Russian / English (`LOCALE=ru` / `LOCALE=en`)  
**Runtime:** Python `3.10+`, `discord-py 2.7.1`, SQLite, asyncio

---

## Highlights

| Area | What it includes |
|---|---|
| **Streams & video** | VK Play Live, VK.com Live, YouTube, Twitch, Kick, Rutube, VK Wall, VK Assets, GoodGame, VK Community Live |
| **Twitch Drops** | Campaign tracking, notifications, status, rewards, scheduling hints |
| **Scheduling** | `game_schedule`, `secret_vendors`, `div2_wendors_week`, clan / college / paradise / legendary events |
| **Discord automation** | Auto-publish, channel notify, webhook management, forum topics, message dispatch |
| **Roles** | Role dependencies, live roles, activity roles, AFK/active roles, event roles |
| **Community** | VK group monitoring, user activity, voice region, silence watchdog, protected channels, `@everyone` / `@here` protection |
| **The Division 2** | Schedule, secret vendors, vendor rotations, clan/college resets, legendary mission rotation, community events |
| **Trello** | Board/card monitoring and Discord notifications |
| **Data safety** | Conservative dead-ID cleanup for JSON, atomic JSON writes, SQLite recovery |
| **Localization** | `lang/strings_ru.json`, `lang/strings_en.json`, `BotStrings` key checks |

---

## Quick start (Windows PowerShell)

```powershell
git clone https://github.com/<your-user>/mythic-shadow-discord-bot.git
cd mythic-shadow-discord-bot

python -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install -r requirements.lock

Copy-Item .env.example .env
# Fill in .env: DISCORD_BOT_TOKEN, SERVER_ID, channels/roles, API keys...

python start.py
```

### Linux / macOS

```bash
git clone https://github.com/<your-user>/mythic-shadow-discord-bot.git
cd mythic-shadow-discord-bot

python3 -m venv .venv
source .venv/bin/activate

python -m pip install -r requirements.lock
cp .env.example .env
$EDITOR .env

python start.py
```

> **Windows PowerShell activation.** If scripts are blocked: `Set-ExecutionPolicy -Scope Process Bypass`, then `.\.venv\Scripts\Activate.ps1`.  
> **No `.gitignore` requirement.** Use `scripts_repeatable/prepare_github.py` for a clean public copy; it generates `.env.example`, excludes secrets/data/caches, and removes unsafe files from the export. It does **not** create `.gitignore`.  
> **Bot uses `sys.executable`.** System Python vs venv depends on which interpreter launched the bot. The project does not vendor its own Python.

---

## Discord setup

1. Create an application + bot in the Discord Developer Portal.  
2. Copy the bot token into `.env`:
   ```ini
   DISCORD_BOT_TOKEN="..."
   SERVER_ID="..."
   COMMAND_PREFIX="!"
   LOCALE="ru"            # or "en"
   TIMEZONE_REGION="Europe/Moscow"
   ```
3. Invite the bot with the permissions your enabled modules need. Typical:  
   `Manage Webhooks`, `Manage Threads`, `Send Messages`, `Send Messages in Threads`, `Embed Links`, `Attach Files`, `Read Message History`, `Manage Roles`, `Manage Channels`, `Add Reactions`.  
   Protection / `@everyone` cleanup may require `Manage Messages`, `Manage Channels`, `Manage Webhooks`.  
4. Enable required **Privileged Gateway Intents** if used in `.env`:  
   `INTENTS_MESSAGE_CONTENT`, `INTENTS_MEMBERS`, `INTENTS_PRESENCES`.  
5. Configure module toggles in `.env`. **Unused modules can stay disabled.**  
   Examples: `ENABLE_VK_WALL_MONITORING`, `ENABLE_YOUTUBE_MONITORING`, `ENABLE_TWITCH_LIVE_MONITORING`, `ENABLE_TWITCH_DROPS_MODULE`, `ENABLE_GAME_SCHEDULE_MODULE`, `ENABLE_TRELLO_MODULE`, `ENABLE_DISCORD_CHANNEL_PROTECTION`.  
6. Put per-source JSON rules in `data/json/...`, or use bot commands (`schedule_reload`, `schedule_config`, `protected_text`, ...).  
   `game_schedule` reads `data/json/system_configs/game_schedule_config.json` + `data/json/game_schedule/*.json`.  
   **Never commit real `.env`, webhook URLs, VK/Discord/Twitch/YouTube tokens, user data, logs, or `data/db`.**

---

## Configuration

- **`.env`.** Copy `.env.example` → `.env`. Secret values stay local.  
- **`data/`.** Runtime user data, per-source configs, caches, DB, logs.  
- **`config/`.** Local/shared JSON settings (`trello`, presence, restart schedule, channel notify, ...).  
- **`lang/`.** Localization. `BotStrings`, `strings_ru`, `strings_en`.  
- **`assets/`.** Images / embeds. 
- **`PROTECTION_PRUNE_DEAD_IDS`.** Conservative cleanup of dead/invalid Discord IDs in protection + `game_schedule` JSON.  
  Dead IDs are removed only on definite `NotFound`, not on `Forbidden`, network errors, or uncertain checks.  
- **`SILENCE_WATCHDOG_*`.** Silence alerts. `ENABLE_SILENCE_WATCHDOG`. `SILENCE_WATCHDOG_DEFAULT_MINUTES`. `SILENCE_WATCHDOG_CHECK_INTERVAL_SECONDS`. `SILENCE_WATCHDOG_ALERT_COOLDOWN_SECONDS`. `SILENCE_WATCHDOG_STARTUP_GRACE_SECONDS`. 
- **`game_schedule`.**  
  ```json
  {
    "channel_id": 123456789012345678,
    "auto_create_thread": true,
    "applied_tags": [],
    "forum_tag_ids": [],
    "ping_role_id": null
  }
  ```
  Per-event files can set `"thread_id"`, `"channel_id"`, `"ping_role_id"`, `"enabled"`, `"days"`, `"time"`.  
  Shared forum + one topic per event = shared `channel_id` + per-file `"thread_id"` **or** `auto_create_thread` + no per-file `thread_id`.  
  **Do not** set a global `thread_id` if you want separate topics. 

---

## Bot control

```text
python start.py
python bot_watchdog.py
python scripts_repeatable/start_bot.py
```

- `schedule_reload` / `schedule_reload_slash`. 
- `schedule_send_week` / `schedule_send_week`. 
- `schedule_config`. 
- `protected_text`, `protected_voice`. 
- `schedule_reload`. 

**Autostart (Windows):**
```powershell
python scripts/setup_autostart.py
python scripts/remove_autostart.py
```
**Stop/restart.** `scripts/stop_bot.py`, `scripts_repeatable/start_bot.py`. 

---

## Project layout

```text
start.py                 # entry point
bot_watchdog.py          # process supervisor
startup/                 # bootstrap, runner, patches, validation
clients/                 # Discord client
modules/
  integrations/          # VK, YouTube, Twitch, Kick, Rutube, Trello, ...
  gaming/                # The Division 2, schedule, Twitch Drops, vendors
  discord_features/      # moderation, roles, activity, channels, automation
modules_utils/           # async, Discord, webhooks, JSON, DB, localization, scheduler
log_system/              # logging + redaction
settings/                # Config, env, data paths, validation
constants/               # BotStrings keys, emoji
lang/                    # Russian / English strings
data/                    # local runtime data (excluded from clean GitHub export)
scripts/                 # setup / maintenance
scripts_repeatable/      # reusable utilities + `prepare_github.py`
tests/                   # unittest + `tests/selftest.py`
```

---

## Development

```powershell
python -m compileall -q clients constants log_system modules modules_utils scripts scripts_repeatable settings startup tests start.py bot_watchdog.py
python tests/selftest.py
python -m unittest discover -s tests -p "test_*.py"
```

Or with the project `package.json` scripts:

```bash
npm test
npm run check:syntax
```

**Current test suite:** `238` unittest tests + `tests/selftest` localization/key checks + smoke imports + SQLite checks.  
**No live Discord checks** are part of the unit suite.

---

## Clean GitHub export

```bash
python scripts_repeatable/prepare_github.py OUTPUT_DIR --force
python scripts_repeatable/prepare_github.py OUTPUT_DIR --force --strict
```

**Copies a safe snapshot** instead of deleting anything from your working folder.  
**Creates `.env.example`.** Full `.env` shape, comments + safe values where possible; secret-looking values (tokens, passwords, webhook URLs, API keys, VK/Discord/Twitch/YouTube secrets, private keys) are blanked.  
**Excludes** `.env`, `data`, `config`, `txt_support`, `__pycache__`, caches, `.db`, `.sqlite`, `.log`, `.migrated`, `.bak`, temp files, snapshots, `trash`, symlinks, generated builds.  

**No `.gitignore`.** Review output + run secret scan + rotate any secret that was ever committed or shared.

---

## Safety

- Keep `.env`, webhook URLs, tokens, `vk_token`, `webhook_url`, `webhook_id`, DB, logs, `data/json/caches`, `permission_blocked_channels`, user IDs out of public repos.  
- `webhook_url` often **contains a secret token inside the URL**.  
- Use `.env.example`, not `.env`. 
- `PROTECT_EVERYONE_HERE_MENTIONS`. 
- `everyone_here_bypass_role_ids`. 

## License

No `LICENSE` file is included in this copy. Add a license before publishing if needed.
