# Prune

![Python](https://img.shields.io/badge/Python-3.8%2B-blue?style=for-the-badge&logo=python)
![Telethon](https://img.shields.io/badge/Telethon-API-blueviolet?style=for-the-badge)
![CustomTkinter](https://img.shields.io/badge/GUI-CustomTkinter-2ea44f?style=for-the-badge)

We all know Telegram is not just for your personal chats anymore. I'm not admitting to anything, but let's just say there is a lot of "free media" to go around there. For some of these, you have to join groups and channels, then their bots tell you to join more, and then you have to join even more if one channel doesn't have every season of what you want. Now you have a lot of bots, groups, and channels **spamming you with questionable media** on a minute-by-minute basis, and someone that looks at your notification bar thinks you have a highly questionable secret life. Depending on the person, things might get pretty manipulative or weird.

Now, considering "some of you" download lots of media from some of these bots and channels, and are too lazy to leave all of them manually after you're done, I present to you: **Prune**.

Its purpose is simple: remove the groups, channels, and bots you don't need anymore. The setup is kinda simple. It runs on Python, so you set up your dependencies, validate your account, and you're good to go.

This is intentionally plain Python source rather than a pre-packaged `.exe`. Since it needs your Telegram API credentials and account login, you shouldn't have to trust a compiled executable with that, especially for a tool you only open once in a while. All the code sits right in `components/prune_app.py` if you want to read through it first, and your credentials and session stay strictly on your machine.

---

## Setup & Usage Guide

Here's what to do in case you want to use this:

1. Run `Setup.bat` and choose whether to install the dependencies in a local `.venv` folder or globally. It will also create a `Launch Prune` shortcut, and you can let it add `Prune` to your Windows Start Menu if you want.

> [!NOTE]
> **API Credentials Needed**
> To actually make use of the app, you need a way for it to interface with your Telegram account. For this, you need to get your official Telegram API credentials directly from Telegram.

2. Visit [my.telegram.org](https://my.telegram.org).
3. Log in with your phone number in international format and the special code you will be sent via the Telegram app.
4. Go to **"API development tools"**.
5. Create a new application.
6. Fill in the fields. The names don't really matter, but they must follow certain rules like *no upper case letters*, a minimum length of 5, and a maximum length of 32 for the short name (which Telegram doesn't bother to tell you). You can set the platform to desktop and leave the URL field empty.

> [!IMPORTANT]
> You will get an `api_id` (a number) and an `api_hash` (a long string). **Keep these safe and only use them in software you absolutely trust.**

7. Go back to the project folder and double-click `Launch Prune`, or search for `Prune` in the Start Menu if you added it there.
8. Log in through the app with your `api_id`, `api_hash`, phone number, auth code, and 2FA password (if prompted).
9. Click **Fetch Chats** to load your groups, channels, and bots. Everything starts on `KEEP` by default, chats you own stay locked, and `Protect folders` keeps your foldered chats safe from bulk actions.
10. Search or filter through the list, mark what you want to **LEAVE** or **KEEP**, and confirm when you're ready.

If you ever want to remove the app later, run `Uninstall.bat` to delete the shortcuts, `.venv`, saved login files, and logs.

---

That's it, basically. This is just a simple passion project I worked on to solve my current dilemma. If you have suggestions for a better way to do a specific task within this project, more features without overengineering, or anything at all, just let me know!

And with all this in mind, happy pruning! *\*popular sea shanty playing in background\**
