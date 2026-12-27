# Prune

> **Bulk leave manager for Telegram.**

![Python](https://img.shields.io/badge/Python-3.8%2B-blue?style=for-the-badge&logo=python)
![Telethon](https://img.shields.io/badge/Telethon-API-blueviolet?style=for-the-badge)
![CustomTkinter](https://img.shields.io/badge/GUI-CustomTkinter-2ea44f?style=for-the-badge)

We (well, some of us) all know Telegram is not just for your personal chats anymore. I'm not admitting to anything, but let's just say there is a lot of "free media" to go around there. For some of these, you have to join groups and channels, then their bots tell you to join more, and then you have to join even more if one channel doesn't have every season of what you want(you get the point). Now you have a lot of bots, groups, and channels **spamming you with questionable media** on a minute-by-minute basis, and someone that looks at your notification bar thinks you have a highly questionable secret life.

Now, considering "some of you" download lots of media from some of these bots and channels, and absolutely cant be bothered with leaving all of them manually after you're done, I present to you: **Prune**.

Its purpose is simple: review and leave the Telegram groups, channels, and bots you don't need anymore, while protecting the chats you own or keep organized in folders.

---

## Features & Safety Rails

- **Creator Protection:** Groups and channels you created are automatically locked to `KEEP`.
- **Folder Protection:** Optional toggle (`Protect folders`) shields chats organized or pinned in your Telegram folders from bulk removal.
- **Scoped Bulk Actions & Filter Chips:** Filter by `All`, `Groups`, `Channels`, `Bots`, or `Leaving` plus live search. Bulk buttons (`Leave Visible` / `Keep Visible`) only act on what you can currently see.
- **Live Blast-Radius Summary:** Real-time breakdown of how many Groups, Channels, and Bots are queued for removal before you confirm.
- **Rate-Limit Aware + Immediate Stop:** Randomized pacing delays, automatic `FloodWait` handling, 500-chat per-run safety cap, and an interruptible **EMERGENCY STOP**.
- **Local Audit Logs:** Every removal run writes a timestamped log to `components/logs/`.

---

## Why Source-Only? (Privacy & Trust)

**Prune intentionally does not ship as a pre-compiled `.exe`.** Because connecting to Telegram requires your `api_id`, `api_hash`, phone number, login code, and (if enabled) 2FA password, you should never have to trust an opaque binary with your account credentials.

- **100% readable Python source:** the entire application lives in [components/prune_app.py](components/prune_app.py).
- **Local-only credentials:** your API keys (`components/.env`) and Telethon session (`components/prune.session`) stay strictly on your machine and only talk directly to Telegram's official MTProto servers.
- **Clean teardown:** run `Uninstall.bat` at any time to wipe the Start Menu shortcut, `.venv`, `.env`, `.session`, and logs in one go.

---

## Setup & Usage Guide

1. Run **`Setup.bat`** and pick whether to install dependencies in an isolated `.venv` (**Local**, recommended) or **Global** system Python.
   - Optionally choose **`Y`** when prompted to add a **Start Menu shortcut**, so you can press `Win`, type **`Prune`**, and launch it cleanly with its custom icon.

> [!NOTE]
> **Official Telegram API Credentials Needed**
> To interface with your Telegram account, you need your own official Telegram API credentials.

2. Visit [my.telegram.org](https://my.telegram.org) and log in with your phone number in international format + the confirmation code sent via Telegram.
3. Go to **"API development tools"** and create a new application.
   - The names don't really matter, though the short name must use lowercase letters/numbers (5-32 chars). Platform can be set to **Desktop** and URL left blank.

> [!IMPORTANT]
> You will receive an `api_id` (a number) and an `api_hash` (a long string). **Keep these private and never share them.**

4. Launch **Prune** via **`Launch Prune`** (in the project folder) or by searching **`Prune`** in the Windows Start Menu. *(For console/debug output, run `components\run_app.bat`.)*
5. Click **Login** and enter your `api_id`, `api_hash`, phone number, Telegram auth code, and 2FA password (if enabled).
6. Click **Fetch Chats**, filter/search through your groups, channels, and bots, mark what to **LEAVE** vs **KEEP**, review the live summary bar, and hit **Execute Removal**.

---

## Uninstalling / Resetting

Run **`Uninstall.bat`** in the project root to interactively remove:
- Start Menu & local `Launch Prune` shortcuts
- The `.venv` virtual environment
- Your saved `components/.env`, `components/*.session*`, and `components/logs/`

---

This is a focused personal utility built to solve a real annoyance cleanly without over-engineering. Suggestions and bug reports are always welcome.

Happy pruning!
