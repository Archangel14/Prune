import os
import sys
import time
import threading
import asyncio
import queue
import random
import ctypes
import traceback
from datetime import datetime
from enum import Enum

import customtkinter as ctk
from dotenv import load_dotenv, set_key
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError, FloodWaitError
from telethon.tl.functions.contacts import BlockRequest
from telethon.tl.functions.messages import GetDialogFiltersRequest
import telethon.utils

# App Identity & Anchored Paths
APP_NAME = "Prune"
APP_SUBTITLE = "Bulk Leave Manager for Telegram"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(APP_DIR, ".env")
SESSION_NAME = os.path.join(APP_DIR, "prune")
LEGACY_SESSION_BASE = os.path.join(APP_DIR, "telegram_bulk_session")
LOGS_DIR = os.path.join(APP_DIR, "logs")
ICON_PATH = os.path.join(APP_DIR, "assets", "prune.ico")

# Windows Single-Instance Mutex & Taskbar AppUserModelID
_INSTANCE_MUTEX = None
if sys.platform == "win32":
    _INSTANCE_MUTEX = ctypes.windll.kernel32.CreateMutexW(
        None, False, "Prune_SingleInstance_Mutex"
    )
    if ctypes.windll.kernel32.GetLastError() == 183:
        sys.exit(0)
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Prune.App.1")
    except Exception:
        pass

load_dotenv(ENV_FILE)


class AppState(Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    AUTH_REQUIRED = "auth_required"
    CONNECTED_IDLE = "connected_idle"
    FETCHING = "fetching"
    EXECUTING = "executing"
    STOPPING = "stopping"


def migrate_legacy_session():
    """Seamlessly migrate legacy telegram_bulk_session.session -> prune.session if needed."""
    new_session = f"{SESSION_NAME}.session"
    old_session = f"{LEGACY_SESSION_BASE}.session"
    if os.path.exists(new_session) or not os.path.exists(old_session):
        return None
    try:
        os.replace(old_session, new_session)
        old_journal = f"{old_session}-journal"
        new_journal = f"{new_session}-journal"
        if os.path.exists(old_journal) and not os.path.exists(new_journal):
            os.replace(old_journal, new_journal)
        return "Migrated existing Telegram session to prune.session."
    except OSError as exc:
        return f"Note: Could not migrate legacy session ({exc})."


def extract_folder_title(raw_title):
    """Safely extract plain text from Telethon DialogFilter.title (str or TextWithEntities)."""
    if raw_title is None:
        return ""
    text = raw_title.text if hasattr(raw_title, "text") else str(raw_title)
    return text.strip()


class TelegramWorker(threading.Thread):
    def __init__(self, command_queue, update_queue):
        super().__init__(daemon=True)
        self.command_queue = command_queue
        self.update_queue = update_queue
        self.loop = asyncio.new_event_loop()
        self.client = None
        self.phone = None
        self.phone_code_hash = None
        self._cancel_lock = threading.Lock()
        self._cancel_requested = False
        self._cancel_event = None

    def request_cancel(self):
        """Thread-safe immediate cancellation signal (wakes active FloodWait/pacing sleeps)."""
        with self._cancel_lock:
            self._cancel_requested = True
            event = self._cancel_event
        if event is not None and not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def reset_cancel(self):
        with self._cancel_lock:
            self._cancel_requested = False
            if self._cancel_event is not None and not self.loop.is_closed():
                try:
                    self.loop.call_soon_threadsafe(self._cancel_event.clear)
                except RuntimeError:
                    pass

    def _is_cancelled(self):
        with self._cancel_lock:
            return self._cancel_requested

    async def _interruptible_sleep(self, seconds):
        """Sleep for `seconds` unless cancelled. Returns True if cancelled."""
        if self._is_cancelled():
            return True
        try:
            await asyncio.wait_for(self._cancel_event.wait(), timeout=seconds)
            return True
        except asyncio.TimeoutError:
            return self._is_cancelled()

    def run(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self.main_loop())
        finally:
            try:
                self.loop.close()
            except Exception:
                pass

    async def main_loop(self):
        self._cancel_event = asyncio.Event()

        migration_note = migrate_legacy_session()
        if migration_note:
            self.update_queue.put({"type": "log", "message": migration_note})

        # Auto-connect if API keys exist in .env
        api_id = os.getenv("API_ID")
        api_hash = os.getenv("API_HASH")
        if api_id and api_hash:
            await self.init_client(api_id, api_hash)

        while True:
            cmd = await self.loop.run_in_executor(None, self.command_queue.get)
            action = cmd.get("action")

            if action == "init_client":
                await self.init_client(cmd["api_id"], cmd["api_hash"])

            elif action == "send_code":
                self.phone = cmd["phone"]
                try:
                    if not self.client:
                        raise RuntimeError("Client not initialized. Re-enter API credentials.")
                    result = await self.client.send_code_request(self.phone)
                    self.phone_code_hash = result.phone_code_hash
                    self.update_queue.put({"type": "code_sent"})
                except Exception as exc:
                    self.update_queue.put(
                        {"type": "auth_error", "step": "phone", "message": str(exc)}
                    )

            elif action == "submit_code":
                try:
                    if not self.client:
                        raise RuntimeError("Client not initialized. Re-enter API credentials.")
                    await self.client.sign_in(
                        self.phone, cmd["code"], phone_code_hash=self.phone_code_hash
                    )
                    await self.send_auth_success()
                except SessionPasswordNeededError:
                    self.update_queue.put({"type": "2fa_needed"})
                except Exception as exc:
                    self.update_queue.put(
                        {"type": "auth_error", "step": "code", "message": str(exc)}
                    )

            elif action == "submit_2fa":
                try:
                    if not self.client:
                        raise RuntimeError("Client not initialized. Re-enter API credentials.")
                    await self.client.sign_in(password=cmd["password"])
                    await self.send_auth_success()
                except Exception as exc:
                    self.update_queue.put(
                        {"type": "auth_error", "step": "2fa", "message": str(exc)}
                    )

            elif action == "logout":
                try:
                    if self.client:
                        await self.client.log_out()
                        await self.client.disconnect()
                        self.client = None
                    self.update_queue.put({"type": "logged_out"})
                except Exception as exc:
                    self.update_queue.put({"type": "error", "message": f"Logout error: {exc}"})

            elif action == "fetch_chats":
                await self.handle_fetch()

            elif action == "leave_chats":
                await self.handle_leave(cmd)

            elif action == "quit":
                if self.client:
                    try:
                        await self.client.disconnect()
                    except Exception:
                        pass
                    self.client = None
                break

    async def init_client(self, api_id, api_hash):
        try:
            parsed_id = int(str(api_id).strip())
            clean_hash = str(api_hash).strip()
            if not clean_hash:
                raise ValueError("API_HASH cannot be empty.")

            if self.client:
                try:
                    await self.client.disconnect()
                except Exception:
                    pass
                self.client = None

            self.client = TelegramClient(SESSION_NAME, parsed_id, clean_hash)
            await self.client.connect()

            if await self.client.is_user_authorized():
                await self.send_auth_success()
            else:
                self.update_queue.put({"type": "auth_needed"})
        except Exception as exc:
            self.update_queue.put({"type": "init_error", "message": f"Connection failed: {exc}"})

    async def send_auth_success(self):
        me = await self.client.get_me()
        name = me.username if me.username else (me.first_name or "User")
        self.update_queue.put({"type": "auth_success", "user": name})

    async def handle_fetch(self):
        try:
            if not self.client or not self.client.is_connected():
                raise RuntimeError("Not connected to Telegram.")

            self.update_queue.put(
                {"type": "fetch_stage", "label": "Fetching dialogs..."}
            )
            self.update_queue.put(
                {"type": "log", "message": "Fetching dialogs (this might take a moment)..."}
            )
            dialogs = await self.client.get_dialogs()

            self.update_queue.put(
                {"type": "fetch_stage", "label": f"Reading folders ({len(dialogs)} dialogs)..."}
            )
            folder_map = {}
            try:
                filters_resp = await self.client(GetDialogFiltersRequest())
                raw_filters = getattr(filters_resp, "filters", filters_resp) or []
                for flt in raw_filters:
                    folder_title = extract_folder_title(getattr(flt, "title", None))
                    if not folder_title:
                        continue

                    excluded_ids = set()
                    for peer in getattr(flt, "exclude_peers", None) or []:
                        try:
                            excluded_ids.add(telethon.utils.get_peer_id(peer))
                        except Exception:
                            pass

                    included_peers = list(getattr(flt, "include_peers", None) or [])
                    pinned_peers = list(getattr(flt, "pinned_peers", None) or [])

                    for peer in included_peers + pinned_peers:
                        try:
                            peer_id = telethon.utils.get_peer_id(peer)
                        except Exception:
                            continue
                        if peer_id in excluded_ids:
                            continue
                        folders = folder_map.setdefault(peer_id, [])
                        if folder_title not in folders:
                            folders.append(folder_title)
            except Exception as exc:
                self.update_queue.put(
                    {"type": "log", "message": f"Note: Could not fetch folders ({exc})"}
                )

            chats = []
            for dialog in dialogs:
                if getattr(dialog.entity, "bot", False):
                    ctype = "Bot"
                elif dialog.is_group:
                    # Check is_group before is_channel so supergroups (megagroups) classify as Group
                    ctype = "Group"
                elif dialog.is_channel:
                    ctype = "Channel"
                else:
                    continue

                chats.append(
                    {
                        "id": dialog.id,
                        "title": dialog.title or "(Untitled)",
                        "type": ctype,
                        "folders": folder_map.get(dialog.id, []),
                        "is_creator": bool(getattr(dialog.entity, "creator", False)),
                    }
                )

            self.update_queue.put({"type": "chats_fetched", "chats": chats})
        except Exception as exc:
            self.update_queue.put({"type": "fetch_error", "message": f"Fetch error: {exc}"})

    async def handle_leave(self, cmd):
        chats_to_leave = cmd["chats"]
        bot_action = cmd.get("bot_action", "BLOCK & DELETE")
        total = len(chats_to_leave)
        processed = 0
        succeeded = 0
        failed = 0
        was_aborted = False

        # Open crash-safe append-only audit log
        log_file = None
        log_path = None
        try:
            os.makedirs(LOGS_DIR, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            log_path = os.path.join(LOGS_DIR, f"prune_{stamp}.log")
            log_file = open(log_path, "a", encoding="utf-8")
            log_file.write(
                f"=== {APP_NAME} Execution Audit ({datetime.now().isoformat(timespec='seconds')}) ===\n"
                f"Selected: {total} | Bot Action: {bot_action}\n\n"
            )
            log_file.flush()
            self.update_queue.put(
                {"type": "log", "message": f"Audit log: {log_path}"}
            )
        except OSError as exc:
            log_file = None
            log_path = None
            self.update_queue.put(
                {"type": "log", "message": f"Note: Could not create audit log file ({exc})"}
            )

        def emit_log(message):
            self.update_queue.put({"type": "log", "message": message})
            if log_file is not None:
                try:
                    ts = datetime.now().strftime("%H:%M:%S")
                    log_file.write(f"[{ts}] {message}\n")
                    log_file.flush()
                except OSError:
                    pass

        try:
            for idx, chat in enumerate(chats_to_leave, 1):
                if self._is_cancelled():
                    was_aborted = True
                    emit_log("\nEMERGENCY STOP TRIGGERED. Aborted.")
                    break

                title = chat["title"]
                chat_id = chat["id"]
                ctype = chat["type"]

                while True:
                    if self._is_cancelled():
                        was_aborted = True
                        break

                    try:
                        if ctype == "Bot":
                            emit_log(f"[{idx}/{total}] Processing Bot '{title}' (ID: {chat_id})...")
                            if bot_action == "BLOCK & DELETE":
                                await self.client(BlockRequest(id=chat_id))
                                emit_log("  OK: Bot blocked.")
                            await self.client.delete_dialog(chat_id)
                            emit_log("  OK: History deleted.")
                        else:
                            emit_log(f"[{idx}/{total}] Leaving {ctype} '{title}' (ID: {chat_id})...")
                            await self.client.delete_dialog(chat_id)
                            emit_log("  OK: Successfully left.")
                        succeeded += 1
                        processed += 1
                        break
                    except FloodWaitError as exc:
                        wait_time = exc.seconds + 10
                        emit_log(
                            f"  Rate limit hit (FloodWait). Waiting {wait_time}s (interruptible)..."
                        )
                        if await self._interruptible_sleep(wait_time):
                            was_aborted = True
                            break
                    except Exception as exc:
                        emit_log(f"  ERROR leaving '{title}': {exc}")
                        failed += 1
                        processed += 1
                        break

                if was_aborted or self._is_cancelled():
                    was_aborted = True
                    emit_log("\nEMERGENCY STOP TRIGGERED. Aborted.")
                    break

                self.update_queue.put(
                    {
                        "type": "progress",
                        "value": processed / total if total else 1.0,
                        "processed": processed,
                        "total": total,
                    }
                )

                if idx < total:
                    sleep_dur = random.uniform(1.5, 3.5)
                    emit_log(f"  Pacing delay {sleep_dur:.1f}s...\n")
                    if await self._interruptible_sleep(sleep_dur):
                        was_aborted = True
                        emit_log("\nEMERGENCY STOP TRIGGERED. Aborted.")
                        break
        finally:
            if log_file is not None:
                try:
                    status_str = "ABORTED" if was_aborted else "COMPLETED"
                    log_file.write(
                        f"\n=== {status_str} | Processed: {processed}/{total} | "
                        f"Succeeded: {succeeded} | Failed: {failed} ===\n"
                    )
                    log_file.flush()
                    log_file.close()
                except OSError:
                    pass

        if was_aborted:
            self.update_queue.put(
                {
                    "type": "aborted",
                    "processed": processed,
                    "succeeded": succeeded,
                    "failed": failed,
                    "total": total,
                }
            )
        else:
            self.update_queue.put(
                {
                    "type": "done",
                    "processed": processed,
                    "succeeded": succeeded,
                    "failed": failed,
                    "total": total,
                }
            )


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("960x760")
        self.minsize(760, 540)
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.command_queue = queue.Queue()
        self.update_queue = queue.Queue()
        self.app_state = AppState.DISCONNECTED
        self.connected_user = ""

        self.chats = []
        self.filtered_chats = []
        self.chat_vars = {}
        self.locked_choices = {}
        self.row_switches = []

        self.login_modal = None
        self.auth_state = "api"
        self.timer_running = False
        self.start_time = 0
        self.search_job = None
        self.render_job = None
        self.lock_job = None
        self.queue_job = None
        self.timer_job = None
        self.render_index = 0
        self.is_rendering = False
        self.post_exec_stale = False
        self._rows_locked = False
        self.empty_state_frame = None

        self.worker = TelegramWorker(self.command_queue, self.update_queue)
        self.worker.start()

        self.build_ui()
        self._apply_window_icon(self)
        # CustomTkinter schedules its default icon ~200ms after init; re-apply ours after it
        self.after(250, lambda: self._apply_window_icon(self))

        if os.getenv("API_ID") and os.getenv("API_HASH"):
            self.set_ui_state(AppState.CONNECTING)
            self.log("Found saved credentials in .env - connecting automatically...")
        else:
            self.set_ui_state(AppState.DISCONNECTED)

        self.check_queue()

    def _apply_window_icon(self, window):
        if sys.platform != "win32" or not os.path.exists(ICON_PATH):
            return
        try:
            if window.winfo_exists():
                window.iconbitmap(ICON_PATH)
        except Exception:
            pass

    def _center_dialog(self, dialog, width, height):
        self.update_idletasks()
        parent_x = self.winfo_rootx()
        parent_y = self.winfo_rooty()
        parent_w = self.winfo_width()
        parent_h = self.winfo_height()
        x = max(0, parent_x + (parent_w - width) // 2)
        y = max(0, parent_y + (parent_h - height) // 2)
        dialog.geometry(f"{width}x{height}+{x}+{y}")

    def build_ui(self):
        # TOP HEADER (Brand / Status / Auth)
        header_frame = ctk.CTkFrame(self, fg_color="transparent")
        header_frame.pack(fill="x", padx=24, pady=(18, 6))

        self.status_dot = ctk.CTkLabel(
            header_frame, text="●", font=ctk.CTkFont(size=18), text_color="#E74C3C"
        )
        self.status_dot.pack(side="left", padx=(0, 6))

        self.status_lbl = ctk.CTkLabel(
            header_frame, text="Disconnected", font=ctk.CTkFont(size=14, weight="bold")
        )
        self.status_lbl.pack(side="left")

        self.auth_btn = ctk.CTkButton(
            header_frame, text="Login", width=130, height=32, command=self.handle_auth_click
        )
        self.auth_btn.pack(side="right")

        # ROW 1: PRIMARY CONTROLS (Scoped Bulk Actions + Folder Guard + Fetch)
        ctrl_frame = ctk.CTkFrame(self, fg_color="transparent")
        ctrl_frame.pack(fill="x", padx=24, pady=(6, 4))

        self.leave_visible_btn = ctk.CTkButton(
            ctrl_frame,
            text="Leave All",
            width=125,
            height=32,
            fg_color="#7F1D1D",
            hover_color="#991B1B",
            command=lambda: self.apply_bulk_action("LEAVE"),
        )
        self.leave_visible_btn.pack(side="left", padx=(0, 6))

        self.keep_visible_btn = ctk.CTkButton(
            ctrl_frame,
            text="Keep All",
            width=120,
            height=32,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self.apply_bulk_action("KEEP"),
        )
        self.keep_visible_btn.pack(side="left", padx=(0, 14))

        self.protect_folders_var = ctk.BooleanVar(value=True)
        self.folder_switch = ctk.CTkSwitch(
            ctrl_frame,
            text="Protect folders",
            variable=self.protect_folders_var,
            command=self.on_protect_folders_toggled,
        )
        self.folder_switch.pack(side="left", padx=(0, 10))

        self.fetch_btn = ctk.CTkButton(
            ctrl_frame,
            text="Fetch Chats",
            width=130,
            height=32,
            font=ctk.CTkFont(weight="bold"),
            command=self.do_fetch,
        )
        self.fetch_btn.pack(side="right")

        # ROW 2: FILTER CHIPS + SEARCH
        filter_frame = ctk.CTkFrame(self, fg_color="transparent")
        filter_frame.pack(fill="x", padx=24, pady=(4, 6))

        self.filter_var = ctk.StringVar(value="All")
        self.filter_chips = ctk.CTkSegmentedButton(
            filter_frame,
            values=["All", "Groups", "Channels", "Bots", "Leaving"],
            width=400,
            height=30,
            dynamic_resizing=False,
            variable=self.filter_var,
            command=self._on_filter_changed,
        )
        self.filter_chips.pack(side="left")

        self.search_entry = ctk.CTkEntry(
            filter_frame, placeholder_text="Search chats or folders...", width=240
        )
        self.search_entry.pack(side="right", fill="x", expand=True, padx=(16, 0))
        self.search_entry.bind("<KeyRelease>", self.filter_chats)

        # LIVE BLAST-RADIUS SUMMARY BAR
        summary_frame = ctk.CTkFrame(self, height=32, corner_radius=6)
        summary_frame.pack(fill="x", padx=24, pady=(2, 6))

        self.summary_lbl = ctk.CTkLabel(
            summary_frame,
            text="Fetch chats to get started.",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#CBD5E1",
            anchor="w",
        )
        self.summary_lbl.pack(fill="x", padx=12, pady=5)

        # SCROLLABLE CHAT LIST
        self.scroll_frame = ctk.CTkScrollableFrame(self, label_text="Chats")
        self.scroll_frame.pack(fill="both", expand=True, padx=24, pady=(2, 6))

        # BOTTOM FRAME (Progress, Read-Only Audit Log, Execution Controls)
        bottom_frame = ctk.CTkFrame(self, fg_color="transparent")
        bottom_frame.pack(fill="x", padx=24, pady=(6, 18))

        prog_frame = ctk.CTkFrame(bottom_frame, fg_color="transparent")
        prog_frame.pack(fill="x", pady=(0, 6))

        self.time_lbl = ctk.CTkLabel(
            prog_frame, text="Elapsed: 00:00", text_color="gray", width=110, anchor="e"
        )
        self.time_lbl.pack(side="right")

        self.prog_count_lbl = ctk.CTkLabel(
            prog_frame, text="0 / 0", text_color="gray", width=160, anchor="e"
        )
        self.prog_count_lbl.pack(side="right", padx=(8, 8))

        self.progress = ctk.CTkProgressBar(prog_frame)
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress.set(0)

        self.logbox = ctk.CTkTextbox(bottom_frame, height=115, state="disabled")
        self.logbox.pack(fill="x", pady=(0, 10))

        self.btn_frame = ctk.CTkFrame(bottom_frame, fg_color="transparent")
        self.btn_frame.pack(fill="x")

        bot_lbl = ctk.CTkLabel(
            self.btn_frame,
            text="Bot Action:",
            text_color="gray",
            font=ctk.CTkFont(weight="bold"),
        )
        bot_lbl.pack(side="left", padx=(0, 8))

        self.bot_action_var = ctk.StringVar(value="BLOCK & DELETE")
        self.bot_seg_button = ctk.CTkSegmentedButton(
            self.btn_frame,
            values=["JUST DELETE", "BLOCK & DELETE"],
            width=270,
            height=32,
            dynamic_resizing=False,
            variable=self.bot_action_var,
        )
        self.bot_seg_button.pack(side="left")

        self.exec_btn = ctk.CTkButton(
            self.btn_frame,
            text="Confirm & Execute Removal",
            fg_color="#C21807",
            hover_color="#8B0000",
            font=ctk.CTkFont(weight="bold"),
            width=260,
            height=40,
            command=self.confirm_execution,
        )
        self.exec_btn.pack(side="right")

        self.stop_btn = ctk.CTkButton(
            self.btn_frame,
            text="EMERGENCY STOP",
            fg_color="#F39C12",
            hover_color="#D68910",
            font=ctk.CTkFont(weight="bold"),
            text_color="black",
            width=260,
            height=40,
            command=self.emergency_stop,
        )

        self.refresh_btn = ctk.CTkButton(
            self.btn_frame,
            text="Finish & Refresh",
            fg_color="#2ECC71",
            hover_color="#27AE60",
            font=ctk.CTkFont(weight="bold"),
            text_color="black",
            width=260,
            height=40,
            command=self.do_fetch,
        )

    def _start_indeterminate_progress(self, label_text):
        self.progress.configure(mode="indeterminate")
        self.progress.start()
        self.prog_count_lbl.configure(text=label_text)

    def _stop_indeterminate_progress(self, value=0.0, label_text="0 / 0"):
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self.progress.set(value)
        self.prog_count_lbl.configure(text=label_text)

    def _show_empty_state(self, title, subtitle="", show_fetch_cta=False):
        if self.render_job:
            self.after_cancel(self.render_job)
            self.render_job = None
        if self.lock_job:
            self.after_cancel(self.lock_job)
            self.lock_job = None
        self.is_rendering = False
        self._rows_locked = False
        self.row_switches = []

        for widget in self.scroll_frame.winfo_children():
            widget.destroy()

        card = ctk.CTkFrame(self.scroll_frame, fg_color="transparent")
        card.pack(expand=True, pady=60)
        self.empty_state_frame = card

        ctk.CTkLabel(
            card,
            text=title,
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color="#E2E8F0",
        ).pack(pady=(0, 6))

        if subtitle:
            ctk.CTkLabel(
                card,
                text=subtitle,
                font=ctk.CTkFont(size=12),
                text_color="gray",
                justify="center",
            ).pack(pady=(0, 16))

        if show_fetch_cta:
            ctk.CTkButton(
                card,
                text="Fetch Chats",
                width=200,
                height=42,
                font=ctk.CTkFont(size=14, weight="bold"),
                command=self.do_fetch,
            ).pack()

    def _set_controls_enabled(self, enabled):
        st = "normal" if enabled else "disabled"
        self.fetch_btn.configure(state=st)
        self.leave_visible_btn.configure(state=st)
        self.keep_visible_btn.configure(state=st)
        self.folder_switch.configure(state=st)
        self.filter_chips.configure(state=st)
        self.search_entry.configure(state=st)
        self.bot_seg_button.configure(state=st)

    def _set_list_controls_enabled(self, enabled):
        st = "normal" if enabled else "disabled"
        self.leave_visible_btn.configure(state=st)
        self.keep_visible_btn.configure(state=st)
        self.filter_chips.configure(state=st)
        self.search_entry.configure(state=st)
        self.bot_seg_button.configure(state=st)

    def _set_row_switches_locked(self, locked):
        """Chunked non-blocking lock/unlock so large chat lists never freeze the Tk mainloop."""
        if self._rows_locked == locked and self.lock_job is None:
            return
        self._rows_locked = locked
        if self.lock_job:
            self.after_cancel(self.lock_job)
            self.lock_job = None

        switches = list(self.row_switches)
        if not switches:
            return

        def process_chunk(start_idx):
            chunk_end = min(start_idx + 15, len(switches))
            for i in range(start_idx, chunk_end):
                sw, is_creator = switches[i]
                if not sw.winfo_exists():
                    continue
                target_state = "disabled" if (is_creator or locked) else "normal"
                sw.configure(state=target_state)
            if chunk_end < len(switches):
                self.lock_job = self.after(10, lambda: process_chunk(chunk_end))
            else:
                self.lock_job = None

        process_chunk(0)

    def set_ui_state(self, state: AppState, username=None):
        self.app_state = state
        if username is not None:
            self.connected_user = username

        if state == AppState.DISCONNECTED:
            self.connected_user = ""
            self._stop_indeterminate_progress(0.0, "0 / 0")
            self.status_dot.configure(text_color="#E74C3C")
            self.status_lbl.configure(text="Disconnected", text_color="gray")
            self.auth_btn.configure(
                text="Login",
                state="normal",
                border_width=0,
                text_color=["#DCE4EE", "#DCE4EE"],
                fg_color=["#3B8ED0", "#1F6AA5"],
                hover_color=["#36719F", "#144870"],
            )
            self.fetch_btn.configure(text="Fetch Chats")
            self._set_controls_enabled(False)
            self.exec_btn.configure(state="disabled")
            self.reset_dashboard(clear_logs=False)
            self._show_empty_state(
                "Not connected to Telegram",
                "Click Login in the top right to connect your account.",
            )

        elif state == AppState.CONNECTING:
            self.status_dot.configure(text_color="#F1C40F")
            self.status_lbl.configure(text="Connecting...", text_color="#F1C40F")
            self.auth_btn.configure(text="Login", state="disabled")
            self._set_controls_enabled(False)
            self.exec_btn.configure(state="disabled")
            self._start_indeterminate_progress("Connecting...")
            if not self.chats:
                self._show_empty_state(
                    "Connecting to Telegram...",
                    "Checking your saved session in the background.",
                )

        elif state == AppState.AUTH_REQUIRED:
            self._stop_indeterminate_progress(0.0, "0 / 0")
            self.status_dot.configure(text_color="#F1C40F")
            self.status_lbl.configure(text="Authentication Required", text_color="#F1C40F")
            self.auth_btn.configure(
                text="Login",
                state="normal",
                border_width=0,
                text_color=["#DCE4EE", "#DCE4EE"],
                fg_color=["#3B8ED0", "#1F6AA5"],
                hover_color=["#36719F", "#144870"],
            )
            self._set_controls_enabled(False)
            self.exec_btn.configure(state="disabled")
            if not self.chats:
                self._show_empty_state(
                    "Authentication required",
                    "Complete the login dialog or click Login to continue.",
                )

        elif state == AppState.CONNECTED_IDLE:
            self.status_dot.configure(text_color="#2ECC71")
            display = f"Connected as @{self.connected_user}" if self.connected_user else "Connected"
            self.status_lbl.configure(text=display, text_color="#2ECC71")
            # Subtle outlined ghost style so Logout doesn't steal focus from Fetch Chats
            self.auth_btn.configure(
                text="Logout",
                state="normal",
                fg_color="transparent",
                border_width=1,
                border_color="#7F1D1D",
                text_color="#F87171",
                hover_color="#450A0A",
            )
            if self.post_exec_stale:
                self._set_controls_enabled(False)
                self.fetch_btn.configure(text="Refresh Chats", state="normal")
                self._set_row_switches_locked(True)
            elif not self.chats:
                self._stop_indeterminate_progress(0.0, "0 / 0")
                self.fetch_btn.configure(text="Fetch Chats", state="normal")
                self.folder_switch.configure(state="normal")
                self._set_list_controls_enabled(False)
                self._show_empty_state(
                    "Ready to prune your Telegram chats",
                    "Load your groups, channels, and bots to review what to keep or leave.",
                    show_fetch_cta=True,
                )
            else:
                self.fetch_btn.configure(text="Refresh Chats", state="normal")
                self.folder_switch.configure(state="normal")
                self._set_list_controls_enabled(True)
                self._set_row_switches_locked(False)
            if self.login_modal and self.login_modal.winfo_exists():
                self.login_modal.destroy()
            self.login_modal = None
            self._sync_action_buttons()

        elif state == AppState.FETCHING:
            self._set_controls_enabled(False)
            self.auth_btn.configure(state="disabled")
            self.exec_btn.configure(state="disabled")
            self._start_indeterminate_progress("Fetching dialogs...")
            self._show_empty_state(
                "Fetching your chats...",
                "Reading dialogs and folder protections from Telegram.",
            )

        elif state == AppState.EXECUTING:
            self._stop_indeterminate_progress(0.0, self.prog_count_lbl.cget("text"))
            self._set_controls_enabled(False)
            self.auth_btn.configure(state="disabled")
            self.exec_btn.pack_forget()
            self.refresh_btn.pack_forget()
            self.stop_btn.configure(state="normal", text="EMERGENCY STOP")
            self.stop_btn.pack(side="right")
            self._set_row_switches_locked(True)

        elif state == AppState.STOPPING:
            self.stop_btn.configure(state="disabled", text="Stopping...")

    def handle_auth_click(self):
        if self.app_state == AppState.CONNECTED_IDLE:
            dialog = ctk.CTkToplevel(self)
            dialog.title("Confirm Logout")
            self._center_dialog(dialog, 360, 175)
            dialog.resizable(False, False)
            dialog.attributes("-topmost", True)
            dialog.grab_set()
            dialog.focus()
            self._apply_window_icon(dialog)
            dialog.after(250, lambda: self._apply_window_icon(dialog))
            dialog.bind("<Escape>", lambda _e: dialog.destroy())

            lbl = ctk.CTkLabel(
                dialog,
                text="Are you sure you want to log out?\nYou will need your phone to sign back in.",
                justify="center",
            )
            lbl.pack(pady=(24, 20), padx=20)

            btn_row = ctk.CTkFrame(dialog, fg_color="transparent")
            btn_row.pack(pady=(0, 16))

            def confirm():
                dialog.destroy()
                self.set_ui_state(AppState.DISCONNECTED)
                self.log("Logging out and invalidating session...")
                self.command_queue.put({"action": "logout"})

            ctk.CTkButton(
                btn_row,
                text="Cancel",
                width=110,
                fg_color="#334155",
                hover_color="#475569",
                command=dialog.destroy,
            ).pack(side="left", padx=8)
            ctk.CTkButton(
                btn_row,
                text="Logout",
                width=110,
                fg_color="#C21807",
                hover_color="#8B0000",
                command=confirm,
            ).pack(side="left", padx=8)
        elif self.app_state in (AppState.DISCONNECTED, AppState.AUTH_REQUIRED):
            self.open_login_modal()

    def open_login_modal(self):
        if self.login_modal and self.login_modal.winfo_exists():
            self.login_modal.destroy()

        self.login_modal = ctk.CTkToplevel(self)
        self.login_modal.title(f"{APP_NAME} - Telegram Authentication")
        self._center_dialog(self.login_modal, 440, 460)
        self.login_modal.attributes("-topmost", True)
        self.login_modal.resizable(False, False)
        self.login_modal.grab_set()
        self.login_modal.focus()
        self._apply_window_icon(self.login_modal)
        self.login_modal.after(250, lambda: self._apply_window_icon(self.login_modal))

        def close_modal(_event=None):
            if self.login_modal and self.login_modal.winfo_exists():
                self.login_modal.destroy()
            self.login_modal = None
            if self.app_state == AppState.CONNECTING:
                self.set_ui_state(AppState.DISCONNECTED)

        self.login_modal.protocol("WM_DELETE_WINDOW", close_modal)
        self.login_modal.bind("<Escape>", close_modal)

        self.modal_container = ctk.CTkFrame(self.login_modal, fg_color="transparent")
        self.modal_container.pack(fill="both", expand=True, padx=30, pady=24)

        self.render_api_setup_view()

    def render_api_setup_view(self):
        for widget in self.modal_container.winfo_children():
            widget.destroy()

        self.auth_state = "api"

        ctk.CTkLabel(
            self.modal_container, text="API Setup", font=ctk.CTkFont(size=22, weight="bold")
        ).pack(pady=(10, 6))

        ctk.CTkLabel(
            self.modal_container,
            text="Get your credentials at my.telegram.org (stored locally only).",
            text_color="gray",
            wraplength=360,
        ).pack(pady=(0, 14))

        self.api_id_entry = ctk.CTkEntry(self.modal_container, placeholder_text="API ID (numbers)")
        self.api_id_entry.pack(fill="x", pady=8)

        self.api_hash_entry = ctk.CTkEntry(
            self.modal_container, placeholder_text="API HASH", show="*"
        )
        self.api_hash_entry.pack(fill="x", pady=8)

        opts_row = ctk.CTkFrame(self.modal_container, fg_color="transparent")
        opts_row.pack(fill="x", pady=(6, 12))

        self.rem_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(opts_row, text="Save to .env", variable=self.rem_var).pack(side="left")

        self.show_hash_var = ctk.BooleanVar(value=False)

        def toggle_hash():
            self.api_hash_entry.configure(show="" if self.show_hash_var.get() else "*")

        ctk.CTkCheckBox(
            opts_row, text="Show API Hash", variable=self.show_hash_var, command=toggle_hash
        ).pack(side="right")

        self.modal_btn = ctk.CTkButton(
            self.modal_container, text="Connect", height=38, command=self.submit_api_keys
        )
        self.modal_btn.pack(pady=(10, 12), fill="x")

        self.modal_err = ctk.CTkLabel(
            self.modal_container, text="", text_color="#E74C3C", wraplength=360
        )
        self.modal_err.pack()

        if os.getenv("API_ID"):
            self.api_id_entry.insert(0, os.getenv("API_ID"))
        if os.getenv("API_HASH"):
            self.api_hash_entry.insert(0, os.getenv("API_HASH"))

        self.api_id_entry.bind("<Return>", lambda _e: self.submit_api_keys())
        self.api_hash_entry.bind("<Return>", lambda _e: self.submit_api_keys())
        self.api_id_entry.focus()

    def submit_api_keys(self):
        api_id = self.api_id_entry.get().strip()
        api_hash = self.api_hash_entry.get().strip()
        if not api_id or not api_hash:
            self.modal_err.configure(text="Both API ID and API HASH are required.")
            return
        if not api_id.isdigit():
            self.modal_err.configure(text="API ID must be a valid integer.")
            return

        if self.rem_var.get():
            try:
                if not os.path.exists(ENV_FILE):
                    open(ENV_FILE, "w", encoding="utf-8").close()
                set_key(ENV_FILE, "API_ID", api_id)
                set_key(ENV_FILE, "API_HASH", api_hash)
            except OSError as exc:
                self.modal_err.configure(text=f"Could not save .env: {exc}")
                return

        self.modal_err.configure(text="")
        self.set_ui_state(AppState.CONNECTING)
        self.modal_btn.configure(state="disabled", text="Connecting...")
        self.command_queue.put({"action": "init_client", "api_id": api_id, "api_hash": api_hash})

    def render_auth_input_view(self, step, desc_text):
        if not self.login_modal or not self.login_modal.winfo_exists():
            self.open_login_modal()

        for widget in self.modal_container.winfo_children():
            widget.destroy()

        self.auth_state = step

        ctk.CTkLabel(
            self.modal_container, text="Authentication", font=ctk.CTkFont(size=22, weight="bold")
        ).pack(pady=(14, 10))

        ctk.CTkLabel(
            self.modal_container, text=desc_text, wraplength=360, justify="center"
        ).pack(pady=(6, 16))

        self.auth_entry = ctk.CTkEntry(self.modal_container)
        self.auth_entry.pack(fill="x", pady=8)
        if step == "2fa":
            self.auth_entry.configure(show="*")
        self.auth_entry.bind("<Return>", lambda _e: self.submit_auth_step())
        self.auth_entry.focus()

        self.modal_btn = ctk.CTkButton(
            self.modal_container, text="Submit", height=38, command=self.submit_auth_step
        )
        self.modal_btn.pack(pady=(14, 8), fill="x")

        if step == "phone":
            ctk.CTkButton(
                self.modal_container,
                text="Back to API Setup",
                height=32,
                fg_color="transparent",
                border_width=1,
                command=self.render_api_setup_view,
            ).pack(pady=(0, 10), fill="x")
        elif step == "code":
            ctk.CTkButton(
                self.modal_container,
                text="Change Phone Number",
                height=32,
                fg_color="transparent",
                border_width=1,
                command=lambda: self.render_auth_input_view(
                    "phone", "Enter your Phone Number (incl. country code, e.g. +1...):"
                ),
            ).pack(pady=(0, 10), fill="x")

        self.modal_err = ctk.CTkLabel(
            self.modal_container, text="", text_color="#E74C3C", wraplength=360
        )
        self.modal_err.pack(pady=(4, 0))

    def submit_auth_step(self):
        val = self.auth_entry.get().strip()
        if not val:
            self.modal_err.configure(text="Please enter a value before submitting.")
            return

        self.modal_err.configure(text="")
        self.modal_btn.configure(state="disabled", text="Submitting...")
        if self.auth_state == "phone":
            self.command_queue.put({"action": "send_code", "phone": val})
        elif self.auth_state == "code":
            self.command_queue.put({"action": "submit_code", "code": val})
        elif self.auth_state == "2fa":
            self.command_queue.put({"action": "submit_2fa", "password": val})

    def _is_protected(self, chat):
        if chat.get("is_creator"):
            return True
        if self.protect_folders_var.get() and chat.get("folders"):
            return True
        return False

    def on_protect_folders_toggled(self):
        if self.protect_folders_var.get():
            for chat in self.chats:
                if chat.get("folders") and chat["id"] in self.chat_vars:
                    self.chat_vars[chat["id"]].set("KEEP")
        self._sync_action_buttons()

    def apply_bulk_action(self, action):
        """Apply LEAVE or KEEP strictly to the currently visible (filtered) chats."""
        if not self.filtered_chats:
            return

        skipped_protected = 0
        for chat in self.filtered_chats:
            chat_id = chat["id"]
            if chat_id not in self.chat_vars:
                continue
            if action == "LEAVE" and self._is_protected(chat):
                self.chat_vars[chat_id].set("KEEP")
                skipped_protected += 1
            elif chat.get("is_creator"):
                self.chat_vars[chat_id].set("KEEP")
            else:
                self.chat_vars[chat_id].set(action)

        self._sync_action_buttons()
        if action == "LEAVE" and skipped_protected > 0:
            self.log(
                f"Marked visible chats for LEAVE ({skipped_protected} creator/folder-protected kept)."
            )

    def _sync_action_buttons(self):
        total = len(self.chats)
        visible = len(self.filtered_chats)

        leave_groups = 0
        leave_channels = 0
        leave_bots = 0
        protected_count = 0

        for chat in self.chats:
            if self._is_protected(chat):
                protected_count += 1
            var = self.chat_vars.get(chat["id"])
            if var is not None and var.get() == "LEAVE":
                ctype = chat["type"]
                if ctype == "Group":
                    leave_groups += 1
                elif ctype == "Channel":
                    leave_channels += 1
                elif ctype == "Bot":
                    leave_bots += 1

        leave_total = leave_groups + leave_channels + leave_bots
        keep_total = total - leave_total

        if self.post_exec_stale:
            self.summary_lbl.configure(
                text="Removal finished - click 'Finish & Refresh' (or Fetch Chats) to reload remaining chats.",
                text_color="#2ECC71",
            )
            self.exec_btn.configure(state="disabled")
            return

        if total == 0:
            self.summary_lbl.configure(
                text="Fetch chats to get started.", text_color="#CBD5E1"
            )
            self.leave_visible_btn.configure(text="Leave All")
            self.keep_visible_btn.configure(text="Keep All")
            self.exec_btn.configure(text="Confirm & Execute Removal", state="disabled")
            return

        summary_text = (
            f"Showing {visible}/{total}   |   "
            f"Leaving: {leave_total} ({leave_groups}G, {leave_channels}C, {leave_bots}B)   |   "
            f"Keeping: {keep_total}   |   Protected: {protected_count}"
        )
        self.summary_lbl.configure(
            text=summary_text,
            text_color="#F87171" if leave_total > 0 else "#CBD5E1",
        )

        is_filtered = visible != total or self.filter_var.get() != "All" or bool(
            self.search_entry.get().strip()
        )
        if is_filtered:
            self.leave_visible_btn.configure(text=f"Leave Visible ({visible})")
            self.keep_visible_btn.configure(text=f"Keep Visible ({visible})")
        else:
            self.leave_visible_btn.configure(text=f"Leave All ({total})")
            self.keep_visible_btn.configure(text=f"Keep All ({total})")

        if leave_total > 0:
            self.exec_btn.configure(text=f"Execute Removal ({leave_total})")
        else:
            self.exec_btn.configure(text="Confirm & Execute Removal")

        can_exec = (
            self.app_state == AppState.CONNECTED_IDLE
            and not self.is_rendering
            and leave_total > 0
        )
        self.exec_btn.configure(state="normal" if can_exec else "disabled")

    def do_fetch(self):
        if self.app_state not in (AppState.CONNECTED_IDLE,):
            return
        self.reset_dashboard(clear_logs=True)
        self.set_ui_state(AppState.FETCHING)
        self.log("Fetching chats...")
        self.command_queue.put({"action": "fetch_chats"})

    def reset_dashboard(self, clear_logs=True):
        if self.render_job:
            self.after_cancel(self.render_job)
            self.render_job = None
        if self.lock_job:
            self.after_cancel(self.lock_job)
            self.lock_job = None
        self.is_rendering = False

        self._stop_indeterminate_progress(0.0, "0 / 0")
        self.time_lbl.configure(text="Elapsed: 00:00")
        self.start_time = 0
        if clear_logs:
            self._clear_logbox()

        self.stop_btn.pack_forget()
        self.refresh_btn.pack_forget()
        self.exec_btn.pack(side="right")

        self.chats = []
        self.filtered_chats = []
        self.chat_vars = {}
        self.locked_choices = {}
        self.row_switches = []
        self._rows_locked = False
        self.post_exec_stale = False
        self.filter_var.set("All")
        prev_search_state = self.search_entry.cget("state")
        self.search_entry.configure(state="normal")
        self.search_entry.delete(0, "end")
        self.search_entry.configure(state=prev_search_state)

        for widget in self.scroll_frame.winfo_children():
            widget.destroy()
        self._sync_action_buttons()

    def _on_filter_changed(self, _value=None):
        self._perform_filter()

    def filter_chats(self, _event=None):
        if self.search_job:
            self.after_cancel(self.search_job)
        self.search_job = self.after(250, self._perform_filter)

    def _perform_filter(self):
        self.search_job = None
        query = self.search_entry.get().strip().lower()
        chip = self.filter_var.get()

        results = []
        for chat in self.chats:
            if chip == "Groups" and chat["type"] != "Group":
                continue
            elif chip == "Channels" and chat["type"] != "Channel":
                continue
            elif chip == "Bots" and chat["type"] != "Bot":
                continue
            elif chip == "Leaving":
                var = self.chat_vars.get(chat["id"])
                if not var or var.get() != "LEAVE":
                    continue

            if query:
                title_match = query in chat["title"].lower()
                folder_match = any(query in f.lower() for f in chat.get("folders", []))
                if not (title_match or folder_match):
                    continue

            results.append(chat)

        self.filtered_chats = results
        self._sync_action_buttons()
        self.render_chats()

    def _on_row_toggle(self, chat_id, _value):
        if self.app_state in (AppState.EXECUTING, AppState.STOPPING) or self.post_exec_stale:
            locked_val = self.locked_choices.get(chat_id)
            if locked_val is not None and chat_id in self.chat_vars:
                self.chat_vars[chat_id].set(locked_val)
            return
        self._sync_action_buttons()

    def render_chats(self):
        if self.render_job:
            self.after_cancel(self.render_job)
            self.render_job = None
        if self.lock_job:
            self.after_cancel(self.lock_job)
            self.lock_job = None

        for widget in self.scroll_frame.winfo_children():
            widget.destroy()
        self.row_switches = []
        self._rows_locked = self.app_state in (AppState.EXECUTING, AppState.STOPPING) or self.post_exec_stale
        self.render_index = 0
        self.is_rendering = True

        if not self.filtered_chats:
            self.is_rendering = False
            self._stop_indeterminate_progress(0.0, "0 / 0")
            msg = (
                "No chats match the current filter."
                if self.chats
                else "No groups, channels, or bots found on this account."
            )
            ctk.CTkLabel(self.scroll_frame, text=msg, text_color="gray").pack(pady=40)
            self._sync_action_buttons()
            return

        self.render_chunk()

    def render_chunk(self):
        chunk_size = 10
        end_idx = min(self.render_index + chunk_size, len(self.filtered_chats))
        is_locked = self.app_state in (AppState.EXECUTING, AppState.STOPPING) or self.post_exec_stale

        for i in range(self.render_index, end_idx):
            chat = self.filtered_chats[i]
            bg_color = "transparent" if i % 2 == 0 else ("#d9d9d9", "#2b2b2b")
            frame = ctk.CTkFrame(self.scroll_frame, fg_color=bg_color, corner_radius=5)
            frame.pack(fill="x", padx=6, pady=2)
            frame.grid_columnconfigure(0, weight=1, minsize=180)
            frame.grid_columnconfigure(1, weight=0, minsize=95)
            frame.grid_columnconfigure(2, weight=0, minsize=165)
            frame.grid_columnconfigure(3, weight=0, minsize=125)

            is_creator = chat.get("is_creator", False)

            title_text = chat["title"]
            if len(title_text) > 48:
                title_text = title_text[:45] + "..."
            title_color = "gray" if is_creator else "#E2E8F0"
            title_lbl = ctk.CTkLabel(
                frame,
                text=title_text,
                font=ctk.CTkFont(weight="bold"),
                text_color=title_color,
                anchor="w",
            )
            title_lbl.grid(row=0, column=0, sticky="ew", padx=(10, 6), pady=5)

            type_text = f"👑 {chat['type']}" if is_creator else chat["type"]
            type_lbl = ctk.CTkLabel(frame, text=type_text, text_color="gray", anchor="w")
            type_lbl.grid(row=0, column=1, sticky="w", padx=4, pady=5)

            if chat.get("folders"):
                folder_str = ", ".join(chat["folders"])
                if len(folder_str) > 22:
                    folder_str = folder_str[:19] + "..."
                folder_lbl = ctk.CTkLabel(
                    frame, text=f"📁 [{folder_str}]", text_color="#F1C40F", anchor="w"
                )
                folder_lbl.grid(row=0, column=2, sticky="w", padx=4, pady=5)
            else:
                ctk.CTkLabel(frame, text="", width=10).grid(
                    row=0, column=2, sticky="w", padx=4, pady=5
                )

            cid = chat["id"]
            switch = ctk.CTkSegmentedButton(
                frame,
                values=["LEAVE", "KEEP"],
                width=116,
                height=26,
                dynamic_resizing=False,
                variable=self.chat_vars[cid],
                command=lambda v, c_id=cid: self._on_row_toggle(c_id, v),
            )
            if is_creator or is_locked:
                switch.configure(state="disabled")
            switch.grid(row=0, column=3, sticky="e", padx=(6, 10), pady=4)
            self.row_switches.append((switch, is_creator))

        self.render_index = end_idx
        if self.render_index < len(self.filtered_chats):
            self.render_job = self.after(15, self.render_chunk)
        else:
            self.render_job = None
            self.is_rendering = False
            if self.app_state == AppState.CONNECTED_IDLE and not self.post_exec_stale:
                self._stop_indeterminate_progress(0.0, "0 / 0")
            self._sync_action_buttons()

    def confirm_execution(self):
        if self.app_state != AppState.CONNECTED_IDLE:
            return

        chats_to_leave = [
            c
            for c in self.chats
            if c["id"] in self.chat_vars and self.chat_vars[c["id"]].get() == "LEAVE"
        ]
        if not chats_to_leave:
            self.log("No chats selected to leave.")
            return

        if len(chats_to_leave) > 500:
            err_dialog = ctk.CTkToplevel(self)
            err_dialog.title("Safety Limit Reached")
            self._center_dialog(err_dialog, 460, 180)
            err_dialog.resizable(False, False)
            err_dialog.attributes("-topmost", True)
            err_dialog.grab_set()
            err_dialog.focus()
            self._apply_window_icon(err_dialog)
            err_dialog.after(250, lambda: self._apply_window_icon(err_dialog))
            err_dialog.bind("<Escape>", lambda _e: err_dialog.destroy())

            ctk.CTkLabel(
                err_dialog,
                text=(
                    "To protect your Telegram account from anti-spam limits,\n"
                    "you can leave a maximum of 500 chats per execution.\n\n"
                    f"You selected {len(chats_to_leave)}. Please mark more chats as KEEP."
                ),
                font=ctk.CTkFont(weight="bold"),
                justify="center",
            ).pack(pady=(22, 16), padx=20)
            ctk.CTkButton(err_dialog, text="Understood", command=err_dialog.destroy).pack()
            return

        groups_n = sum(1 for c in chats_to_leave if c["type"] == "Group")
        channels_n = sum(1 for c in chats_to_leave if c["type"] == "Channel")
        bots_n = sum(1 for c in chats_to_leave if c["type"] == "Bot")
        bot_mode = self.bot_action_var.get()

        breakdown_parts = []
        if groups_n:
            breakdown_parts.append(f"- {groups_n} Group(s)")
        if channels_n:
            breakdown_parts.append(f"- {channels_n} Channel(s)")
        if bots_n:
            breakdown_parts.append(f"- {bots_n} Bot(s)  [{bot_mode}]")
        breakdown = "\n".join(breakdown_parts)

        dialog = ctk.CTkToplevel(self)
        dialog.title("Confirm Permanent Removal")
        modal_h = 176 + (22 * len(breakdown_parts))
        self._center_dialog(dialog, 410, modal_h)
        dialog.resizable(False, False)
        dialog.attributes("-topmost", True)
        dialog.grab_set()
        dialog.focus()
        self._apply_window_icon(dialog)
        dialog.after(250, lambda: self._apply_window_icon(dialog))
        dialog.bind("<Escape>", lambda _e: dialog.destroy())

        ctk.CTkLabel(
            dialog,
            text=f"You are about to permanently remove {len(chats_to_leave)} chat(s):",
            font=ctk.CTkFont(size=14, weight="bold"),
            justify="center",
        ).pack(pady=(18, 8), padx=20)

        ctk.CTkLabel(
            dialog,
            text=breakdown,
            font=ctk.CTkFont(size=13),
            text_color="#F87171",
            justify="left",
        ).pack(pady=(0, 8), padx=20)

        ctk.CTkLabel(
            dialog,
            text="This action cannot be undone. Are you sure?",
            text_color="gray",
        ).pack(pady=(0, 14))

        btn_row = ctk.CTkFrame(dialog, fg_color="transparent")
        btn_row.pack(pady=(0, 16))

        def execute():
            dialog.destroy()
            self.locked_choices = {cid: var.get() for cid, var in self.chat_vars.items()}
            self._stop_indeterminate_progress(0.0, f"0 / {len(chats_to_leave)}")
            self.worker.reset_cancel()
            self.command_queue.put(
                {
                    "action": "leave_chats",
                    "chats": chats_to_leave,
                    "bot_action": bot_mode,
                }
            )
            self.set_ui_state(AppState.EXECUTING)
            self.log(f"\nStarting removal of {len(chats_to_leave)} chat(s)...")
            self.start_timer()

        ctk.CTkButton(
            btn_row,
            text="Cancel",
            width=125,
            height=34,
            fg_color="#334155",
            hover_color="#475569",
            command=dialog.destroy,
        ).pack(side="left", padx=6)
        ctk.CTkButton(
            btn_row,
            text="Yes, Execute Removal",
            width=175,
            height=34,
            fg_color="#C21807",
            hover_color="#8B0000",
            font=ctk.CTkFont(weight="bold"),
            command=execute,
        ).pack(side="left", padx=6)

    def emergency_stop(self):
        if self.app_state != AppState.EXECUTING:
            return
        self.log("\nSending Emergency Stop signal...")
        self.set_ui_state(AppState.STOPPING)
        self.worker.request_cancel()

    def start_timer(self):
        self.start_time = time.time()
        self.timer_running = True
        self.update_timer()

    def update_timer(self):
        if self.timer_running:
            elapsed = int(time.time() - self.start_time)
            mins, secs = divmod(elapsed, 60)
            self.time_lbl.configure(text=f"Elapsed: {mins:02d}:{secs:02d}")
            self.timer_job = self.after(1000, self.update_timer)

    def stop_timer(self):
        self.timer_running = False
        if self.timer_job:
            self.after_cancel(self.timer_job)
            self.timer_job = None

    def finish_execution(self):
        self.stop_timer()
        self.stop_btn.pack_forget()
        self.stop_btn.configure(state="normal", text="EMERGENCY STOP")
        self.exec_btn.pack_forget()
        self.refresh_btn.pack(side="right")
        self.post_exec_stale = True
        self.set_ui_state(AppState.CONNECTED_IDLE)

    def log(self, msg):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", msg + "\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def _clear_logbox(self):
        self.logbox.configure(state="normal")
        self.logbox.delete("0.0", "end")
        self.logbox.configure(state="disabled")

    def check_queue(self):
        try:
            while True:
                msg = self.update_queue.get_nowait()
                msg_type = msg["type"]

                if msg_type == "auth_success":
                    user = msg.get("user", "")
                    self.set_ui_state(AppState.CONNECTED_IDLE, user)
                    self.log(f"Connected securely as @{user}. Ready to fetch chats.")

                elif msg_type == "auth_needed":
                    self.set_ui_state(AppState.AUTH_REQUIRED)
                    self.render_auth_input_view(
                        "phone", "Enter your Phone Number (incl. country code, e.g. +1...):"
                    )

                elif msg_type == "code_sent":
                    self.set_ui_state(AppState.AUTH_REQUIRED)
                    self.render_auth_input_view(
                        "code", "Enter the Authentication Code sent to your Telegram app:"
                    )

                elif msg_type == "2fa_needed":
                    self.set_ui_state(AppState.AUTH_REQUIRED)
                    self.render_auth_input_view(
                        "2fa", "Enter your Two-Step Verification Password:"
                    )

                elif msg_type == "init_error":
                    self.log(f"ERROR: {msg['message']}")
                    if self.login_modal and self.login_modal.winfo_exists():
                        if hasattr(self, "modal_err") and self.modal_err.winfo_exists():
                            self.modal_err.configure(text=msg["message"])
                        if hasattr(self, "modal_btn") and self.modal_btn.winfo_exists():
                            self.modal_btn.configure(state="normal", text="Connect")
                    self.set_ui_state(AppState.DISCONNECTED)

                elif msg_type == "auth_error":
                    if self.login_modal and self.login_modal.winfo_exists():
                        if hasattr(self, "modal_err") and self.modal_err.winfo_exists():
                            self.modal_err.configure(text=msg["message"])
                        if hasattr(self, "modal_btn") and self.modal_btn.winfo_exists():
                            self.modal_btn.configure(state="normal", text="Submit")
                    self.set_ui_state(AppState.AUTH_REQUIRED)

                elif msg_type == "logged_out":
                    self.log("Successfully logged out.")
                    self.set_ui_state(AppState.DISCONNECTED)

                elif msg_type == "fetch_stage":
                    if self.app_state == AppState.FETCHING:
                        self.prog_count_lbl.configure(text=msg.get("label", "Fetching..."))

                elif msg_type == "fetch_error":
                    self._stop_indeterminate_progress(0.0, "0 / 0")
                    self.log(f"ERROR: {msg['message']}")
                    if self.app_state == AppState.FETCHING:
                        self.set_ui_state(AppState.CONNECTED_IDLE)

                elif msg_type == "error":
                    self._stop_indeterminate_progress(0.0, "0 / 0")
                    self.log(f"ERROR: {msg['message']}")
                    if self.app_state == AppState.FETCHING:
                        self.set_ui_state(AppState.CONNECTED_IDLE)

                elif msg_type == "chats_fetched":
                    self.chats = msg["chats"]
                    # Upfront initialization guarantees every chat_id exists in chat_vars
                    self.chat_vars = {
                        chat["id"]: ctk.StringVar(value="KEEP") for chat in self.chats
                    }
                    self.filter_var.set("All")
                    self.filtered_chats = list(self.chats)
                    self.set_ui_state(AppState.CONNECTED_IDLE)
                    self.log(f"Loaded {len(self.chats)} chats (default: KEEP).")
                    if self.chats:
                        self.prog_count_lbl.configure(text="Rendering list...")
                        self.render_chats()
                    else:
                        self._show_empty_state(
                            "No groups, channels, or bots found",
                            "This Telegram account has no removable groups, channels, or bots.",
                            show_fetch_cta=True,
                        )

                elif msg_type == "log":
                    self.log(msg["message"])

                elif msg_type == "progress":
                    self.progress.set(msg["value"])
                    self.prog_count_lbl.configure(
                        text=f"{msg.get('processed', 0)} / {msg.get('total', 0)}"
                    )

                elif msg_type == "aborted":
                    proc = msg.get("processed", 0)
                    tot = msg.get("total", 0)
                    ok = msg.get("succeeded", 0)
                    fail = msg.get("failed", 0)
                    self.progress.set(proc / tot if tot else 0)
                    self.prog_count_lbl.configure(text=f"{proc} / {tot}")
                    self.log(
                        f"\nAborted cleanly ({proc}/{tot} processed - {ok} succeeded, {fail} failed)."
                    )
                    self.finish_execution()

                elif msg_type == "done":
                    tot = msg.get("total", 0)
                    ok = msg.get("succeeded", 0)
                    fail = msg.get("failed", 0)
                    self.progress.set(1.0)
                    self.prog_count_lbl.configure(text=f"{tot} / {tot}")
                    self.log(f"\nProcess complete! ({ok} succeeded, {fail} failed).")
                    self.finish_execution()
        except queue.Empty:
            pass
        except Exception as exc:
            print(f"UI Queue Error: {exc}")

        self.queue_job = self.after(100, self.check_queue)

    def on_closing(self):
        # Stop progress animation and cancel pending UI callbacks
        try:
            self.progress.stop()
        except Exception:
            pass
        for job_attr in ("search_job", "render_job", "lock_job", "queue_job", "timer_job"):
            job = getattr(self, job_attr, None)
            if job:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
                setattr(self, job_attr, None)
        self.timer_running = False

        # Gracefully abort active work, drain stale queued commands, & disconnect SQLite cleanly
        self.worker.request_cancel()
        while True:
            try:
                self.command_queue.get_nowait()
            except queue.Empty:
                break
        self.command_queue.put({"action": "quit"})
        if self.worker.is_alive():
            self.worker.join(timeout=2.5)
        self.destroy()


def _report_fatal_crash(exc):
    tb = traceback.format_exc()
    log_path = os.path.join(LOGS_DIR, "crash.log")
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n=== {datetime.now().isoformat(timespec='seconds')} ===\n{tb}\n")
    except OSError:
        log_path = None

    if sys.stderr is not None:
        try:
            sys.stderr.write(tb)
        except Exception:
            pass

    if sys.platform == "win32":
        details = f"{APP_NAME} encountered an unexpected error:\n\n{exc}"
        if log_path:
            details += f"\n\nFull traceback saved to:\n{log_path}"
        try:
            ctypes.windll.user32.MessageBoxW(0, details, f"{APP_NAME} - Error", 0x10)
        except Exception:
            pass


if __name__ == "__main__":
    try:
        app = App()
        app.protocol("WM_DELETE_WINDOW", app.on_closing)
        app.mainloop()
    except Exception as fatal_exc:
        _report_fatal_crash(fatal_exc)
        sys.exit(1)
