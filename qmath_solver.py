import ctypes
from ctypes import wintypes
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
import keyboard
import pyautogui
from PIL import Image


APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.getenv("LOCALAPPDATA", APP_DIR)) / "QMathSolver" / "config.json"
DEFAULT_LOG_PATH = Path(os.getenv("APPDATA", "")) / ".minecraft" / "logs" / "latest.log"
MAX_LOG_LINE_LENGTH = 4096
CHALLENGE_COOLDOWN_SECONDS = 3.0
MAX_OPERAND_DIGITS = 6
MAX_BINARY_DIGITS = 32
MAX_ANSWER_DIGITS = MAX_OPERAND_DIGITS * 2
LOGO_ASSET = "imgs/qmath_logo.png"

NUMBER_SLOTS = {
    "0": (6, 5), "1": (5, 4), "2": (6, 4),
    "3": (7, 4), "4": (5, 3), "5": (6, 3),
    "6": (7, 3), "7": (5, 2), "8": (6, 2),
    "9": (7, 2),
}
SUBMIT_SLOT = (2, 2)
CALIBRATION = {"x1": 0, "y1": 0, "dx": 0, "dy": 0}


def get_candidate_log_paths():
    """Discover all latest.log files across Vanilla, Fabric, Forge, and mod launchers."""
    appdata = Path(os.getenv("APPDATA", ""))
    userprofile = Path(os.getenv("USERPROFILE", ""))
    candidates = set()

    # 1. Default .minecraft directory
    default_log = appdata / ".minecraft" / "logs" / "latest.log"
    if default_log.is_file():
        candidates.add(default_log)

    # 2. Profiles defined in launcher_profiles.json (custom gameDir for Fabric/Forge/installations)
    profiles_file = appdata / ".minecraft" / "launcher_profiles.json"
    if profiles_file.is_file():
        try:
            with open(profiles_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                for profile in data.get("profiles", {}).values():
                    gdir = profile.get("gameDir")
                    if gdir:
                        cand = Path(gdir) / "logs" / "latest.log"
                        if cand.is_file():
                            candidates.add(cand)
        except Exception:
            pass

    # 3. .minecraft subdirectories (installations, profiles, versions)
    for sub in ("installations", "profiles", "versions"):
        sub_dir = appdata / ".minecraft" / sub
        if sub_dir.is_dir():
            try:
                for cand in sub_dir.glob("*/logs/latest.log"):
                    if cand.is_file():
                        candidates.add(cand)
            except Exception:
                pass

    # 4. Known third-party launchers (Prism Launcher, Modrinth, CurseForge, Lunar, Feather)
    for root in (
        appdata / "PrismLauncher" / "instances",
        appdata / "com.modrinth.theseus" / "profiles",
        userprofile / "curseforge" / "minecraft" / "Instances",
        userprofile / ".lunarclient" / "offline" / "multiver",
        appdata / ".feather" / "user-mods",
    ):
        if root.is_dir():
            try:
                for cand in root.glob("*/logs/latest.log"):
                    if cand.is_file():
                        candidates.add(cand)
                for cand in root.glob("*/.minecraft/logs/latest.log"):
                    if cand.is_file():
                        candidates.add(cand)
            except Exception:
                pass

    return sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True)


def find_active_log_path():
    """Return the most recently modified latest.log among candidate paths."""
    candidates = get_candidate_log_paths()
    if candidates:
        return candidates[0]
    return DEFAULT_LOG_PATH


def resource_path(relative_path):
    return Path(getattr(sys, "_MEIPASS", APP_DIR)) / relative_path


def is_minecraft_window_title(title):
    normalized = (title or "").casefold()
    if not normalized or "launcher" in normalized:
        return False
    return any(k in normalized for k in ("minecraft", "lunar", "badlion", "feather", "essential"))


def is_minecraft_foreground():
    """Check if the active window belongs to Minecraft (by title or process name)."""
    try:
        title = pyautogui.getActiveWindowTitle()
        if title:
            return is_minecraft_window_title(title)
    except Exception:
        pass

    # Fallback checking active window process (for borderless / fullscreen modes)
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buff = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buff, length + 1)
                if is_minecraft_window_title(buff.value):
                    return True

            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value:
                h_proc = kernel32.OpenProcess(0x1000, False, pid.value)
                if h_proc:
                    try:
                        proc_buff = ctypes.create_unicode_buffer(1024)
                        size = wintypes.DWORD(len(proc_buff))
                        if kernel32.QueryFullProcessImageNameW(h_proc, 0, proc_buff, ctypes.byref(size)):
                            proc_name = Path(proc_buff.value).name.casefold()
                            if proc_name in ("javaw.exe", "java.exe"):
                                return True
                    finally:
                        kernel32.CloseHandle(h_proc)
    except Exception:
        pass
    return False


def ensure_minecraft_foreground():
    if not is_minecraft_foreground():
        raise RuntimeError("Minecraft must be the active window")


def is_recent_duplicate(challenge, previous_challenge, previous_at, now):
    return (
        challenge == previous_challenge
        and now - previous_at < CHALLENGE_COOLDOWN_SECONDS
    )


def get_screen_pos(col, row):
    x = CALIBRATION["x1"] + (col - 1) * CALIBRATION["dx"]
    y = CALIBRATION["y1"] + (row - 1) * CALIBRATION["dy"]
    return int(x), int(y)


def eval_math(n1, op, n2):
    n1, n2 = int(n1), int(n2)
    if op == "+":
        return n1 + n2
    if op == "-":
        return n1 - n2
    if op.lower() in {"*", "x", "×"}:
        return n1 * n2
    if op == "/":
        return n1 // n2
    raise ValueError(f"Unsupported operator: {op}")


def parse_challenge(line):
    if len(line) > MAX_LOG_LINE_LENGTH:
        return None

    clean_line = re.sub(r"§[0-9a-fk-or]", "", line.strip(), flags=re.IGNORECASE)
    chat_marker = re.search(r"\[CHAT\]\s*", clean_line, re.IGNORECASE)
    if not chat_marker:
        return None

    message = clean_line[chat_marker.end():].strip()
    if message.startswith("<"):
        return None

    match = re.fullmatch(
        rf"\*?\s*Solve\s*:?\s*(\d{{1,{MAX_OPERAND_DIGITS}}})"
        rf"\s*([+\-*/x×])\s*(\d{{1,{MAX_OPERAND_DIGITS}}})\s*",
        message,
        re.IGNORECASE,
    )
    if match:
        n1, op, n2 = match.groups()
        try:
            return f"{n1} {op} {n2}", eval_math(n1, op, n2)
        except (ValueError, ZeroDivisionError):
            return None

    match = re.fullmatch(
        rf"\*?\s*Convert\s+to\s+decimal\s*:?\s*"
        rf"([01]{{1,{MAX_BINARY_DIGITS}}})\s*",
        message,
        re.IGNORECASE,
    )
    if match:
        binary = match.group(1)
        return f"{binary} (binary)", int(binary, 2)
    return None


def perform_automine():
    """Execute automine procedure: held click + F3+T then release click."""
    try:
        ensure_minecraft_foreground()
    except Exception:
        return False

    mouse_held = False
    f3_held = False
    try:
        # Press and HOLD the left mouse button (prolonged click)
        mouse_held = True
        pyautogui.mouseDown(button="left")
        time.sleep(0.15)

        # While click is held, press F3+T to reload resources
        ensure_minecraft_foreground()
        f3_held = True
        keyboard.press("f3")
        time.sleep(0.05)
        keyboard.press_and_release("t")
        time.sleep(0.05)
        keyboard.release("f3")
        f3_held = False
        time.sleep(0.1)

        # Release the mouse button
        pyautogui.mouseUp(button="left")
        mouse_held = False
        return True
    except Exception:
        # Ensure mouse and keyboard are released even on error
        if mouse_held:
            try:
                pyautogui.mouseUp(button="left")
            except Exception:
                pass
        if f3_held:
            try:
                keyboard.release("f3")
            except Exception:
                pass
        return False


ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


class DelaysModal(ctk.CTkToplevel):
    """Modal dialog for configuring input delay timings with smooth animations."""

    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Input Delays & Settings")
        self.geometry("490x440")
        self.resizable(False, False)
        self.configure(fg_color=parent.BG)
        self.transient(parent)
        self.grab_set()

        self._closing = False
        self.attributes("-alpha", 0.0)
        self.protocol("WM_DELETE_WINDOW", self.smooth_close)

        try:
            x = parent.winfo_x() + (parent.winfo_width() - 490) // 2
            y = parent.winfo_y() + (parent.winfo_height() - 440) // 2
            self.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass

        # Header
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=22, pady=(18, 4))
        ctk.CTkLabel(
            header, text="⚙ Input Delays & Timing", anchor="w",
            font=("Segoe UI", 16, "bold"), text_color="#F3F7FB"
        ).pack(fill="x")
        ctk.CTkLabel(
            header, text="Fine-tune delay durations between simulated inputs to match your ping.",
            anchor="w", wraplength=440, font=("Segoe UI", 11), text_color=parent.MUTED
        ).pack(fill="x", pady=(2, 0))

        # Sliders Card (Subtle dark border, no neon)
        card = ctk.CTkFrame(self, fg_color=parent.CARD, border_width=1, border_color="#182738", corner_radius=10)
        card.pack(fill="x", padx=20, pady=(10, 14))

        def create_slider(label_text, attr_name, default_val, min_val, max_val, hint):
            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=16, pady=5)

            top_row = ctk.CTkFrame(row, fg_color="transparent")
            top_row.pack(fill="x")
            ctk.CTkLabel(
                top_row, text=label_text, anchor="w",
                font=("Segoe UI", 11, "bold"), text_color="#F3F7FB"
            ).pack(side="left")
            val_lbl = ctk.CTkLabel(
                top_row, text=f"{default_val} ms", anchor="e",
                font=("Segoe UI", 11, "bold"), text_color=parent.ORANGE
            )
            val_lbl.pack(side="right")

            ctk.CTkLabel(
                row, text=hint, anchor="w",
                font=("Segoe UI", 10), text_color=parent.MUTED
            ).pack(fill="x", pady=(1, 3))

            slider = ctk.CTkSlider(
                row, from_=min_val, to=max_val,
                number_of_steps=int((max_val - min_val) / 50),
                button_color="#087FA5", button_hover_color="#0A95BE",
                progress_color="#087FA5"
            )
            slider.set(default_val)
            slider.pack(fill="x")

            def on_change(value):
                val = int(value)
                setattr(parent, attr_name, val)
                val_lbl.configure(text=f"{val} ms")

            slider.configure(command=on_change)

        create_slider("Open chat (T key)", "delay_chat",
                      getattr(parent, "delay_chat", 200), 50, 2000,
                      "Pause after pressing T before typing command")
        create_slider("/qmath command", "delay_cmd",
                      getattr(parent, "delay_cmd", 800), 100, 3000,
                      "Pause for server to open chest interface")
        create_slider("Digit clicks", "delay_digit",
                      getattr(parent, "delay_digit", 500), 50, 2000,
                      "Interval between clicking each number slot")
        create_slider("Submit click", "delay_submit",
                      getattr(parent, "delay_submit", 300), 50, 2000,
                      "Pause before clicking the submit slot (2,2)")

        # Modal Actions
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(fill="x", padx=20, pady=(0, 16))

        self.save_btn = ctk.CTkButton(
            actions, text="Save Settings", width=120, height=36, corner_radius=8,
            command=self._save_settings, font=("Segoe UI", 12, "bold"),
            fg_color="#087FA5", hover_color="#0A95BE"
        )
        self.save_btn.pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            actions, text="Close", width=86, height=36, corner_radius=8,
            command=self.smooth_close, font=("Segoe UI", 12),
            fg_color="#1E293B", hover_color="#334155"
        ).pack(side="right")

        self._fade_in()

    def _fade_in(self, target=0.98, step=0.14, delay=14):
        def _tick(cur):
            if not self.winfo_exists() or self._closing:
                return
            cur = round(min(target, cur + step), 2)
            try:
                self.attributes("-alpha", cur)
            except Exception:
                pass
            if cur < target:
                self.after(delay, lambda: _tick(cur))
        self.after(10, lambda: _tick(0.0))

    def smooth_close(self, on_finish=None, step=0.15, delay=12):
        if self._closing:
            return
        self._closing = True

        def _tick(cur):
            if not self.winfo_exists():
                return
            cur = round(max(0.0, cur - step), 2)
            try:
                self.attributes("-alpha", cur)
            except Exception:
                pass
            if cur > 0.0:
                self.after(delay, lambda: _tick(cur))
            else:
                if on_finish:
                    on_finish()
                self.destroy()

        try:
            cur = float(self.attributes("-alpha"))
        except Exception:
            cur = 1.0
        _tick(cur)

    def _save_settings(self):
        self.parent.save_config()
        self.save_btn.configure(text="✓ Saved!")
        self.after(1200, lambda: self.save_btn.configure(text="Save Settings"))


class CalibrationModal(ctk.CTkToplevel):
    """Modal dialog guiding step-by-step grid calibration with smooth animations."""

    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Grid Calibration Assistant")
        self.geometry("520x460")
        self.resizable(False, False)
        self.configure(fg_color=parent.BG)
        self.transient(parent)
        self.grab_set()

        self.cancelled = False
        self._closing = False
        self.attributes("-alpha", 0.0)
        self.protocol("WM_DELETE_WINDOW", self.cancel_calibration)

        try:
            x = parent.winfo_x() + (parent.winfo_width() - 520) // 2
            y = parent.winfo_y() + (parent.winfo_height() - 460) // 2
            self.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=22, pady=(18, 4))
        ctk.CTkLabel(
            header, text="🎯 Grid Calibration Assistant", anchor="w",
            font=("Segoe UI", 16, "bold"), text_color="#F3F7FB"
        ).pack(fill="x")
        ctk.CTkLabel(
            header, text="Open /qmath in Minecraft and press 'C' at the two indicated slots.",
            anchor="w", wraplength=470, font=("Segoe UI", 11), text_color=parent.MUTED
        ).pack(fill="x", pady=(2, 0))

        # Steps container
        steps_frame = ctk.CTkFrame(self, fg_color="transparent")
        steps_frame.pack(fill="x", padx=20, pady=10)

        # Step 1 Card (Subtle dark border, no neon)
        self.step1_card = ctk.CTkFrame(
            steps_frame, fg_color="#112033", border_width=1, border_color="#182738", corner_radius=10
        )
        self.step1_card.pack(fill="x", pady=(0, 6))
        row1 = ctk.CTkFrame(self.step1_card, fg_color="transparent")
        row1.pack(fill="x", padx=14, pady=10)
        self.step1_badge = ctk.CTkLabel(
            row1, text="1", width=28, height=28, corner_radius=14,
            fg_color="#087FA5", text_color="#FFFFFF", font=("Segoe UI", 13, "bold")
        )
        self.step1_badge.pack(side="left", padx=(0, 10))
        t1_box = ctk.CTkFrame(row1, fg_color="transparent")
        t1_box.pack(side="left", fill="x", expand=True)
        self.step1_title = ctk.CTkLabel(
            t1_box, text="Step 1: Top-Left Slot (1, 1)", anchor="w",
            font=("Segoe UI", 12, "bold"), text_color="#F3F7FB"
        )
        self.step1_title.pack(fill="x")
        self.step1_detail = ctk.CTkLabel(
            t1_box, text="Hover cursor over center of slot (1, 1) and press 'C'", anchor="w",
            font=("Segoe UI", 10), text_color=parent.MUTED
        )
        self.step1_detail.pack(fill="x")

        # Step 2 Card (Subtle dark border, no neon)
        self.step2_card = ctk.CTkFrame(
            steps_frame, fg_color=parent.CARD, border_width=1, border_color="#182738", corner_radius=10
        )
        self.step2_card.pack(fill="x", pady=(0, 6))
        row2 = ctk.CTkFrame(self.step2_card, fg_color="transparent")
        row2.pack(fill="x", padx=14, pady=10)
        self.step2_badge = ctk.CTkLabel(
            row2, text="2", width=28, height=28, corner_radius=14,
            fg_color="#1E293B", text_color=parent.MUTED, font=("Segoe UI", 13, "bold")
        )
        self.step2_badge.pack(side="left", padx=(0, 10))
        t2_box = ctk.CTkFrame(row2, fg_color="transparent")
        t2_box.pack(side="left", fill="x", expand=True)
        self.step2_title = ctk.CTkLabel(
            t2_box, text="Step 2: Bottom-Right Slot (9, 6)", anchor="w",
            font=("Segoe UI", 12, "bold"), text_color=parent.MUTED
        )
        self.step2_title.pack(fill="x")
        self.step2_detail = ctk.CTkLabel(
            t2_box, text="Hover cursor over center of slot (9, 6) and press 'C'", anchor="w",
            font=("Segoe UI", 10), text_color=parent.MUTED
        )
        self.step2_detail.pack(fill="x")

        # Status guide box (Subtle dark border, no neon)
        guide_box = ctk.CTkFrame(self, fg_color="#081424", border_width=1, border_color="#142338", corner_radius=10)
        guide_box.pack(fill="x", padx=20, pady=(0, 12))
        g_row = ctk.CTkFrame(guide_box, fg_color="transparent")
        g_row.pack(fill="x", padx=14, pady=10)
        self.status_msg_lbl = ctk.CTkLabel(
            g_row, text="● Waiting for Step 1: Hover over slot (1, 1) and press 'C'...",
            anchor="w", font=("Segoe UI", 11, "bold"), text_color=parent.CYAN
        )
        self.status_msg_lbl.pack(fill="x")

        # Actions
        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(0, 16))
        self.cancel_btn = ctk.CTkButton(
            btn_row, text="Cancel", width=96, height=36, corner_radius=8,
            command=self.cancel_calibration, font=("Segoe UI", 12),
            fg_color="#1E293B", hover_color="#334155"
        )
        self.cancel_btn.pack(side="right")

        self._fade_in()
        threading.Thread(target=self._run_calibration, daemon=True).start()

    def _fade_in(self, target=0.98, step=0.14, delay=14):
        def _tick(cur):
            if not self.winfo_exists() or self._closing:
                return
            cur = round(min(target, cur + step), 2)
            try:
                self.attributes("-alpha", cur)
            except Exception:
                pass
            if cur < target:
                self.after(delay, lambda: _tick(cur))
        self.after(10, lambda: _tick(0.0))

    def smooth_close(self, on_finish=None, step=0.15, delay=12):
        if self._closing:
            return
        self._closing = True

        def _tick(cur):
            if not self.winfo_exists():
                return
            cur = round(max(0.0, cur - step), 2)
            try:
                self.attributes("-alpha", cur)
            except Exception:
                pass
            if cur > 0.0:
                self.after(delay, lambda: _tick(cur))
            else:
                if on_finish:
                    on_finish()
                self.destroy()

        try:
            cur = float(self.attributes("-alpha"))
        except Exception:
            cur = 1.0
        _tick(cur)

    def set_step(self, step):
        if step == 2:
            self.step1_card.configure(fg_color=self.parent.CARD, border_color="#182738")
            self.step1_badge.configure(fg_color="#104736", text="✓")
            self.step1_title.configure(text_color=self.parent.GREEN)

            self.step2_card.configure(fg_color="#112033", border_color="#182738")
            self.step2_badge.configure(fg_color="#087FA5", text_color="#FFFFFF")
            self.step2_title.configure(text_color="#F3F7FB")
            self.status_msg_lbl.configure(
                text="● Waiting for Step 2: Hover over slot (9, 6) and press 'C'...",
                text_color=self.parent.ORANGE
            )

    def cancel_calibration(self):
        self.cancelled = True
        self.parent.calib_btn.configure(state="normal")
        self.smooth_close()

    def _run_calibration(self):
        try:
            x1, y1 = self.parent.capture_c_position()
            if self.cancelled:
                return
            self.after(0, lambda: self.set_step(2))

            x9, y6 = self.parent.capture_c_position()
            if self.cancelled:
                return
            if x9 <= x1 or y6 <= y1 or (x9 - x1) < 80 or (y6 - y1) < 50:
                raise ValueError("Points must run from top-left to bottom-right")

            CALIBRATION.update(x1=x1, y1=y1, dx=(x9 - x1) / 8, dy=(y6 - y1) / 5)
            self.parent.is_calibrated = True
            self.parent.is_waiting_event = True

            def _on_success():
                self.step2_badge.configure(fg_color="#104736", text="✓")
                self.step2_title.configure(text_color=self.parent.GREEN)
                self.status_msg_lbl.configure(
                    text="✓ Calibration complete! Grid is ready.",
                    text_color=self.parent.GREEN
                )
                self.cancel_btn.configure(text="Done", fg_color="#087FA5", command=self.smooth_close)
                self.parent.update_grid_status_ui(True)
                self.parent.set_status(
                    "Active and waiting",
                    "The log is connected. You can return to the game.",
                    self.parent.GREEN
                )
                self.after(800, self.smooth_close)

            self.after(0, _on_success)

            if self.parent.automine_enabled and not self.parent.automine_running:
                time.sleep(0.5)
                self.parent.set_status(
                    "Running Automine",
                    "Calibration complete. Starting Automine…",
                    self.parent.CYAN
                )
                time.sleep(0.5)
                self.parent._execute_automine_async()

        except Exception as error:
            if not self.cancelled:
                self.after(0, lambda err=error: (
                    self.status_msg_lbl.configure(text=f"Calibration error: {err}", text_color=self.parent.RED),
                    self.parent.set_status("Calibration failed", str(err), self.parent.RED)
                ))
        finally:
            self.after(0, lambda: self.parent.calib_btn.configure(state="normal", text="Recalibrate"))


class QMathApp(ctk.CTk):
    BG = "#07111F"
    CARD = "#0F1D2E"
    CARD_HOVER = "#14263B"
    MUTED = "#90A3B8"
    CYAN = "#16C7E8"
    GREEN = "#25D977"
    ORANGE = "#FFB84D"
    RED = "#FF647C"
    PURPLE = "#A78BFA"
    SWITCH_OFF = "#374151"

    BASE_HEIGHT = 620
    SETTINGS_EXTRA = 240

    def __init__(self):
        super().__init__()
        self.title("QMath Solver")
        self.geometry(f"580x{self.BASE_HEIGHT}")
        self.resizable(False, False)
        self.configure(fg_color=self.BG)
        self.protocol("WM_DELETE_WINDOW", self.close_app)

        try:
            self.iconbitmap(resource_path("imgs/qmath.ico"))
        except Exception:
            pass

        self.auto_detect_log = True
        self.log_path = find_active_log_path()
        self.is_calibrated = False
        self.is_waiting_event = False
        self.is_closing = False
        self.log_changed = False

        # Automine state — shared between both tabs
        self.automine_enabled = False
        self.automine_running = False
        self._automine_lock = threading.Lock()
        self._syncing_automine = False  # reentrance guard for switch sync

        self.config = {
            "delay_chat": 200,
            "delay_cmd": 800,
            "delay_digit": 500,
            "delay_submit": 300,
            "auto_detect_log": True,
            "log_path": "",
        }
        self.load_config()
        self.delay_chat = self.config.get("delay_chat", 200)
        self.delay_cmd = self.config.get("delay_cmd", 800)
        self.delay_digit = self.config.get("delay_digit", 500)
        self.delay_submit = self.config.get("delay_submit", 300)

        self.build_ui()
        self.update_grid_status_ui(self.is_calibrated)
        # Sync automine UI to loaded config state
        if self.automine_enabled:
            self._set_automine(True)
        self.refresh_log_label()
        self._register_hotkeys()
        threading.Thread(target=self.tail_log, daemon=True).start()

    # ─── HOTKEYS ──────────────────────────────────────────────────────
    def _register_hotkeys(self):
        """Register Alt+A hotkey for one-shot automine."""
        keyboard.add_hotkey("alt+a", self._hotkey_automine, suppress=False)

    def _hotkey_automine(self):
        """Called from the hotkey thread — fire automine once on main thread."""
        if self.is_closing or self.automine_running:
            return
        self.after(0, self._fire_automine_once)

    def _fire_automine_once(self):
        """Execute automine one time (one-shot), then stop."""
        if self.is_closing:
            return
        self._execute_automine_async()

    # ─── AUTOMINE STATE MANAGEMENT ────────────────────────────────────
    def _set_automine(self, enabled: bool):
        """Set automine-with-qmath state (only affects Qmath Solve tab switch)."""
        if self._syncing_automine:
            return
        self._syncing_automine = True
        try:
            self.automine_enabled = enabled

            # Sync Qmath Solve tab switch
            if hasattr(self, "qmath_automine_switch"):
                if enabled:
                    self.qmath_automine_switch.select()
                else:
                    self.qmath_automine_switch.deselect()

            # Update visual indicators
            self._update_automine_visuals()
        finally:
            self._syncing_automine = False

    def _update_automine_visuals(self):
        """Update visual indicators for automine state in Qmath tab."""
        if hasattr(self, "qmath_automine_label"):
            color = self.GREEN if self.automine_enabled else self.MUTED
            text = "Enabled" if self.automine_enabled else "Disabled"
            self.qmath_automine_label.configure(text=text, text_color=color)

    def _on_qmath_automine_switch(self):
        """Called when the Qmath Solve tab automine switch is toggled."""
        enabled = self.qmath_automine_switch.get() == 1
        self._set_automine(enabled)

    def _execute_automine_async(self):
        """Run automine in a background thread to avoid blocking UI."""
        if self.automine_running:
            return
        with self._automine_lock:
            if self.automine_running:
                return
            self.automine_running = True

        def _run():
            try:
                self.after(0, lambda: self._update_automine_running_status(True))
                success = perform_automine()
                if success:
                    self.after(0, lambda: self.set_status(
                        "Automine complete",
                        "Held click + F3+T completed successfully.",
                        self.GREEN
                    ))
                else:
                    self.after(0, lambda: self.set_status(
                        "Automine failed",
                        "Make sure Minecraft is the active window.",
                        self.RED
                    ))
            finally:
                self.automine_running = False
                self.after(0, lambda: self._update_automine_running_status(False))

        threading.Thread(target=_run, daemon=True).start()

    def _update_automine_running_status(self, running):
        """Update UI to reflect automine execution state."""
        if hasattr(self, "automine_activity_lbl"):
            if running:
                self.automine_activity_lbl.configure(
                    text="Running…", text_color=self.ORANGE
                )
            else:
                self.automine_activity_lbl.configure(
                    text="✓ Ready", text_color=self.GREEN
                )
        # Update automine tab status card
        if hasattr(self, "automine_status_title"):
            if running:
                self.automine_status_dot.configure(text_color=self.ORANGE)
                self.automine_status_title.configure(text="Running…")
                self.automine_status_detail.configure(text="Held click + F3+T in progress…")
            else:
                self.automine_status_dot.configure(text_color=self.GREEN)
                self.automine_status_title.configure(text="Complete")
                self.automine_status_detail.configure(text="Ready to run again.")

    # ─── BUILD UI ─────────────────────────────────────────────────────
    def build_ui(self):
        # ── Header (outside tabs) ──
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=20, pady=(14, 6))

        logo = Image.open(resource_path(LOGO_ASSET))
        self.logo_image = ctk.CTkImage(light_image=logo, dark_image=logo, size=(48, 48))
        ctk.CTkLabel(header, text="", image=self.logo_image).pack(side="left", padx=(0, 12))

        title_box = ctk.CTkFrame(header, fg_color="transparent")
        title_box.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            title_box, text="QMath Solver", anchor="w",
            font=("Segoe UI", 21, "bold"), text_color="#F3F7FB"
        ).pack(fill="x")
        ctk.CTkLabel(
            title_box, text="Minecraft Challenges · Automine", anchor="w",
            font=("Segoe UI", 11), text_color=self.MUTED
        ).pack(fill="x", pady=(2, 0))

        # Top-right quick access to Delays modal
        self.top_delays_btn = ctk.CTkButton(
            header, text="⚙ Delays & Config", width=130, height=34, corner_radius=8,
            command=self.open_delays_modal, font=("Segoe UI", 11, "bold"),
            fg_color="#16273B", hover_color=self.CARD_HOVER, text_color=self.CYAN,
            border_width=1, border_color="#223A57"
        )
        self.top_delays_btn.pack(side="right", padx=(8, 0))

        # ── Tabview ──
        self.tabview = ctk.CTkTabview(
            self, fg_color=self.BG, corner_radius=10,
            segmented_button_fg_color=self.CARD,
            segmented_button_selected_color="#087FA5",
            segmented_button_selected_hover_color="#0A95BE",
            segmented_button_unselected_color=self.CARD,
            segmented_button_unselected_hover_color=self.CARD_HOVER,
        )
        self.tabview.pack(fill="both", expand=True, padx=18, pady=(0, 10))

        tab_qmath = self.tabview.add("Solve")
        tab_automine = self.tabview.add("Automine")

        self._build_qmath_tab(tab_qmath)
        self._build_automine_tab(tab_automine)

    # ─── QMATH SOLVE TAB (NO SCROLL) ──────────────────────────────────
    def _build_qmath_tab(self, parent):
        container = ctk.CTkFrame(parent, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=4, pady=2)

        # ── Card 1: Status & Last Challenge Monitor (Dual-Column) ──
        status_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        status_card.pack(fill="x", pady=(2, 6))

        content_row = ctk.CTkFrame(status_card, fg_color="transparent")
        content_row.pack(fill="x", padx=16, pady=10)

        # Left Column: Status indicator & Log info
        left_col = ctk.CTkFrame(content_row, fg_color="transparent")
        left_col.pack(side="left", fill="both", expand=True)

        status_row = ctk.CTkFrame(left_col, fg_color="transparent")
        status_row.pack(fill="x")
        self.status_dot = ctk.CTkLabel(
            status_row, text="●", width=18, font=("Segoe UI", 16), text_color=self.ORANGE
        )
        self.status_dot.pack(side="left", padx=(0, 6))
        self.status_title = ctk.CTkLabel(
            status_row, text="Calibration required", anchor="w",
            font=("Segoe UI", 15, "bold"), text_color="#F3F7FB"
        )
        self.status_title.pack(side="left", fill="x", expand=True)

        self.status_detail = ctk.CTkLabel(
            left_col, text="Calibrate the grid to get started.",
            anchor="w", justify="left", wraplength=310,
            font=("Segoe UI", 11), text_color=self.MUTED
        )
        self.status_detail.pack(fill="x", pady=(3, 2))

        self.log_lbl = ctk.CTkLabel(
            left_col, text="", anchor="w",
            font=("Segoe UI", 10), text_color=self.MUTED
        )
        self.log_lbl.pack(fill="x")

        # Right Column: Last Challenge Box
        challenge_box = ctk.CTkFrame(
            content_row, fg_color="#07111F", border_width=1, border_color="#1A3452",
            corner_radius=8, width=175
        )
        challenge_box.pack(side="right", fill="y", padx=(10, 0))

        ctk.CTkLabel(
            challenge_box, text="LAST CHALLENGE", anchor="w",
            font=("Segoe UI", 9, "bold"), text_color=self.CYAN
        ).pack(fill="x", padx=12, pady=(8, 1))

        self.last_event_lbl = ctk.CTkLabel(
            challenge_box, text="No challenges yet", anchor="w",
            font=("Segoe UI", 13, "bold"), text_color="#F3F7FB"
        )
        self.last_event_lbl.pack(fill="x", padx=12, pady=(0, 8))

        # ── Card 2: Automine Switch ──
        automine_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        automine_card.pack(fill="x", pady=(0, 6))
        am_row = ctk.CTkFrame(automine_card, fg_color="transparent")
        am_row.pack(fill="x", padx=16, pady=10)

        am_left = ctk.CTkFrame(am_row, fg_color="transparent")
        am_left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            am_left, text="⛏  Automine Workflow", anchor="w",
            font=("Segoe UI", 13, "bold"), text_color="#F3F7FB"
        ).pack(fill="x")
        ctk.CTkLabel(
            am_left, text="Automatically hold left click + press F3+T after solving.",
            anchor="w", font=("Segoe UI", 10), text_color=self.MUTED
        ).pack(fill="x", pady=(1, 2))
        ctk.CTkLabel(
            am_left, text="Quick shortcut: Alt + A (run once manually)",
            anchor="w", font=("Segoe UI", 10), text_color=self.PURPLE
        ).pack(fill="x")

        am_right = ctk.CTkFrame(am_row, fg_color="transparent")
        am_right.pack(side="right", padx=(10, 0))

        self.qmath_automine_label = ctk.CTkLabel(
            am_right, text="Disabled", anchor="e", width=60,
            font=("Segoe UI", 10, "bold"), text_color=self.MUTED
        )
        self.qmath_automine_label.pack(side="left", padx=(0, 6))

        self.qmath_automine_switch = ctk.CTkSwitch(
            am_right, text="", width=48,
            command=self._on_qmath_automine_switch,
            progress_color=self.GREEN,
            button_color="#F3F7FB",
            button_hover_color="#D6E0EA",
            fg_color=self.SWITCH_OFF
        )
        self.qmath_automine_switch.pack(side="left")

        # ── Card 3: Calibration & Log Actions ──
        calib_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        calib_card.pack(fill="x", pady=(0, 6))

        ctk.CTkLabel(
            calib_card, text="CALIBRATION & LOG CONFIGURATION", anchor="w",
            font=("Segoe UI", 10, "bold"), text_color=self.CYAN
        ).pack(fill="x", padx=16, pady=(10, 4))

        status_pill_box = ctk.CTkFrame(calib_card, fg_color="#07111F", border_width=1, border_color="#1A3452", corner_radius=6)
        status_pill_box.pack(fill="x", padx=16, pady=(0, 6))
        self.grid_status_lbl = ctk.CTkLabel(
            status_pill_box, text="● Grid: Calibration required", anchor="w",
            font=("Segoe UI", 11, "bold"), text_color=self.ORANGE
        )
        self.grid_status_lbl.pack(fill="x", padx=10, pady=5)

        ctk.CTkLabel(
            calib_card,
            text="Slots: (1, 1) top-left to (9, 6) bottom-right. Click Calibrate to launch assistant.",
            anchor="w", font=("Segoe UI", 10), text_color=self.MUTED
        ).pack(fill="x", padx=16, pady=(0, 10))

        # Action Buttons Row
        actions = ctk.CTkFrame(calib_card, fg_color="transparent")
        actions.pack(fill="x", padx=16, pady=(0, 12))

        self.calib_btn = ctk.CTkButton(
            actions, text="🎯 Calibrate Grid", height=38, corner_radius=8,
            command=self.start_calibration, font=("Segoe UI", 12, "bold"),
            fg_color="#087FA5", hover_color="#0A95BE"
        )
        self.calib_btn.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.delays_btn = ctk.CTkButton(
            actions, text="⚙ Delays", width=96, height=38, corner_radius=8,
            command=self.open_delays_modal, font=("Segoe UI", 11, "bold"),
            fg_color="#1A2D44", hover_color="#263D5C", text_color=self.CYAN
        )
        self.delays_btn.pack(side="left", padx=(0, 6))

        self.auto_log_btn = ctk.CTkButton(
            actions, text="↺ Auto Log", width=86, height=38, corner_radius=8,
            command=self.reset_auto_log, font=("Segoe UI", 11, "bold"),
            fg_color="#1A2940", hover_color="#253B57"
        )
        self.auto_log_btn.pack(side="left", padx=(0, 6))

        self.choose_log_btn = ctk.CTkButton(
            actions, text="📁 Browse...", width=86, height=38, corner_radius=8,
            command=self.select_log, font=("Segoe UI", 11, "bold"),
            fg_color="#1A2940", hover_color="#253B57"
        )
        self.choose_log_btn.pack(side="left")

        # ── Card 4: Clean Footer ──
        footer = ctk.CTkFrame(container, fg_color="#0B1626", corner_radius=8)
        footer.pack(fill="x", pady=(2, 0))
        ctk.CTkLabel(
            footer, text="Mineshaft Tycoon · Minecraft Java Edition", anchor="w",
            font=("Segoe UI", 10), text_color="#64748B"
        ).pack(side="left", padx=12, pady=7)
        ctk.CTkLabel(
            footer, text="Hotkeys: C · Alt+A", anchor="e",
            font=("Segoe UI", 10, "bold"), text_color=self.GREEN
        ).pack(side="right", padx=12, pady=7)

    # ─── AUTOMINE TAB (NO SCROLL) ─────────────────────────────────────
    def _build_automine_tab(self, parent):
        container = ctk.CTkFrame(parent, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=4, pady=2)

        # ── Main info card ──
        toggle_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        toggle_card.pack(fill="x", pady=(2, 6))

        toggle_header = ctk.CTkFrame(toggle_card, fg_color="transparent")
        toggle_header.pack(fill="x", padx=16, pady=(12, 4))

        ctk.CTkLabel(
            toggle_header, text="⛏", font=("Segoe UI", 23),
            text_color=self.PURPLE
        ).pack(side="left", padx=(0, 12))

        toggle_text = ctk.CTkFrame(toggle_header, fg_color="transparent")
        toggle_text.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            toggle_text, text="Standalone Automine", anchor="w",
            font=("Segoe UI", 17, "bold"), text_color="#F3F7FB"
        ).pack(fill="x")
        ctk.CTkLabel(
            toggle_text, text="Simulates holding left click and sending F3+T.", anchor="w",
            font=("Segoe UI", 11), text_color=self.MUTED
        ).pack(fill="x", pady=(2, 0))

        # Hotkey badge
        hotkey_row = ctk.CTkFrame(toggle_card, fg_color="transparent")
        hotkey_row.pack(fill="x", padx=16, pady=(4, 12))
        hotkey_badge = ctk.CTkFrame(hotkey_row, fg_color="#1A2940", corner_radius=7)
        hotkey_badge.pack(side="left")
        ctk.CTkLabel(
            hotkey_badge, text="Alt + A", anchor="w",
            font=("Consolas", 12, "bold"), text_color=self.CYAN
        ).pack(padx=9, pady=5)
        ctk.CTkLabel(
            hotkey_row, text="Global hotkey to run once anytime", anchor="w",
            font=("Segoe UI", 11), text_color=self.MUTED
        ).pack(side="left", padx=(10, 0))

        # ── Status card ──
        status_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        status_card.pack(fill="x", pady=(0, 6))
        status_row = ctk.CTkFrame(status_card, fg_color="transparent")
        status_row.pack(fill="x", padx=16, pady=(10, 2))
        self.automine_status_dot = ctk.CTkLabel(
            status_row, text="●", width=20, font=("Segoe UI", 16),
            text_color=self.MUTED
        )
        self.automine_status_dot.pack(side="left", padx=(0, 8))
        self.automine_status_title = ctk.CTkLabel(
            status_row, text="Ready", anchor="w",
            font=("Segoe UI", 15, "bold"), text_color="#F3F7FB"
        )
        self.automine_status_title.pack(side="left", fill="x", expand=True)
        self.automine_status_detail = ctk.CTkLabel(
            status_card,
            text="Ready to run. Minecraft window check is active before firing.",
            anchor="w", justify="left", wraplength=480,
            font=("Segoe UI", 11), text_color=self.MUTED
        )
        self.automine_status_detail.pack(fill="x", padx=16, pady=(0, 10))

        # ── Activity & Trigger card ──
        activity_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        activity_card.pack(fill="x", pady=(0, 6))

        act_row = ctk.CTkFrame(activity_card, fg_color="transparent")
        act_row.pack(fill="x", padx=16, pady=12)

        act_left = ctk.CTkFrame(act_row, fg_color="transparent")
        act_left.pack(side="left", fill="x", expand=True)

        ctk.CTkLabel(
            act_left, text="ACTIVITY STATUS", anchor="w",
            font=("Segoe UI", 10, "bold"), text_color=self.CYAN
        ).pack(fill="x")
        self.automine_activity_lbl = ctk.CTkLabel(
            act_left, text="No activity yet", anchor="w",
            font=("Segoe UI", 12, "bold"), text_color=self.MUTED
        )
        self.automine_activity_lbl.pack(fill="x", pady=(2, 0))

        self.manual_automine_btn = ctk.CTkButton(
            act_row, text="Run now", width=120, height=36, corner_radius=8,
            command=self._manual_automine, font=("Segoe UI", 12, "bold"),
            fg_color="#087FA5", hover_color="#0A95BE"
        )
        self.manual_automine_btn.pack(side="right")

        # ── Safety Notice Card ──
        safety_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        safety_card.pack(fill="x", pady=(0, 2))
        ctk.CTkLabel(
            safety_card, text="SAFETY & USAGE NOTICE", anchor="w",
            font=("Segoe UI", 10, "bold"), text_color=self.ORANGE
        ).pack(fill="x", padx=16, pady=(10, 2))
        ctk.CTkLabel(
            safety_card,
            text="Automine uses Minecraft's native F3+T resource reload while holding left click.\n"
                 "Input is only sent if Minecraft is the active foreground window.\n"
                 "You can also enable automatic Automine after solving in the Solve tab.",
            anchor="w", justify="left", font=("Segoe UI", 10), text_color=self.MUTED
        ).pack(fill="x", padx=16, pady=(0, 10))

    def _manual_automine(self):
        """Manually trigger automine from the button."""
        self._execute_automine_async()

    # ─── CONFIG ───────────────────────────────────────────────────────
    def load_config(self):
        try:
            if CONFIG_PATH.is_file():
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.config.update(data)
                    for k in ("delay_chat", "delay_cmd", "delay_digit", "delay_submit"):
                        if k in data:
                            setattr(self, k, data[k])
                    # Restore automine state if saved
                    if "automine_enabled" in data:
                        self.automine_enabled = data["automine_enabled"]
                    if "auto_detect_log" in data:
                        self.auto_detect_log = bool(data["auto_detect_log"])
                    if not self.auto_detect_log and data.get("log_path"):
                        saved_path = Path(data["log_path"])
                        if saved_path.is_file():
                            self.log_path = saved_path
        except Exception:
            pass

    def save_config(self):
        try:
            self.config = {
                "delay_chat": getattr(self, "delay_chat", 200),
                "delay_cmd": getattr(self, "delay_cmd", 800),
                "delay_digit": getattr(self, "delay_digit", 500),
                "delay_submit": getattr(self, "delay_submit", 300),
                "automine_enabled": self.automine_enabled,
                "auto_detect_log": self.auto_detect_log,
                "log_path": str(self.log_path) if getattr(self, "log_path", None) else "",
            }
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=4)
            self.set_status(
                "Settings saved",
                "Input delays and settings were saved successfully.", self.GREEN
            )
        except Exception as e:
            self.set_status("Could not save settings", str(e), self.RED)

    # ─── MODALS & HELPERS ─────────────────────────────────────────────
    def open_delays_modal(self):
        DelaysModal(self)

    def update_grid_status_ui(self, is_calibrated: bool):
        if hasattr(self, "grid_status_lbl"):
            if is_calibrated:
                self.grid_status_lbl.configure(
                    text="● Grid: Calibrated (9×6 Matrix)",
                    text_color=self.GREEN
                )
            else:
                self.grid_status_lbl.configure(
                    text="● Grid: Calibration required",
                    text_color=self.ORANGE
                )

    # ─── APP LIFECYCLE ────────────────────────────────────────────────
    def close_app(self):
        self.is_closing = True
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        # Small delay to let pending .after() calls drain before destroy
        self.after(100, self.destroy)

    def set_status(self, title, detail, color):
        self.after(0, lambda: (
            self.status_title.configure(text=title),
            self.status_detail.configure(text=detail),
            self.status_dot.configure(text_color=color),
        ))

    def set_last_event(self, text):
        self.after(0, lambda: self.last_event_lbl.configure(text=text))

    def refresh_log_label(self):
        connected = self.log_path.is_file()
        source = self.log_path.parent.parent.name if self.log_path.parent.name == "logs" else self.log_path.parent.name
        mode_badge = "Auto" if self.auto_detect_log else "Manual"
        label = f"{'Log connected' if connected else 'Log not found'}  ·  {source} [{mode_badge}]"
        self.log_lbl.configure(text=label, text_color=self.MUTED if connected else self.RED)

    def reset_auto_log(self):
        self.auto_detect_log = True
        active = find_active_log_path()
        if active:
            self.log_path = active
        self.log_changed = True
        self.save_config()
        self.refresh_log_label()
        source = self.log_path.parent.parent.name if self.log_path.parent.name == "logs" else self.log_path.parent.name
        self.set_status(
            "Auto log active",
            f"Now monitoring active instance: {source}", self.GREEN
        )

    def select_log(self):
        selected = filedialog.askopenfilename(
            title="Select latest.log",
            filetypes=[("Minecraft logs", "*.log"), ("All files", "*.*")]
        )
        if selected:
            self.log_path = Path(selected)
            self.auto_detect_log = False
            self.log_changed = True
            self.save_config()
            self.refresh_log_label()
            self.set_status(
                "Log connected",
                f"Selected: {self.log_path.name} (Manual mode)", self.CYAN
            )

    # ─── CALIBRATION ──────────────────────────────────────────────────
    def start_calibration(self):
        self.calib_btn.configure(state="disabled")
        self.is_waiting_event = False
        CalibrationModal(self)

    @staticmethod
    def capture_c_position():
        keyboard.wait("c")
        position = pyautogui.position()
        while keyboard.is_pressed("c"):
            time.sleep(0.05)
        return position

    # ─── SOLVE & SUBMIT ──────────────────────────────────────────────
    def solve_and_submit(self, expression, answer):
        if answer < 0:
            raise ValueError("The /qmath keypad does not support negative answers")

        answer_str = str(answer)
        if len(answer_str) > MAX_ANSWER_DIGITS:
            raise ValueError("The answer exceeds the safety limit")
        self.set_status(
            "Challenge detected",
            f"{expression} = {answer_str}. Submitting answer…",
            self.CYAN
        )
        self.set_last_event(f"{expression}  =  {answer_str}")

        ensure_minecraft_foreground()
        pyautogui.press("t")
        time.sleep(getattr(self, "delay_chat", 200) / 1000.0)
        ensure_minecraft_foreground()
        keyboard.write("/qmath", delay=0.05)
        ensure_minecraft_foreground()
        pyautogui.press("enter")
        time.sleep(getattr(self, "delay_cmd", 800) / 1000.0)

        for digit in answer_str:
            ensure_minecraft_foreground()
            pyautogui.moveTo(*get_screen_pos(*NUMBER_SLOTS[digit]), duration=0.1)
            ensure_minecraft_foreground()
            pyautogui.click()
            time.sleep(getattr(self, "delay_digit", 500) / 1000.0)

        ensure_minecraft_foreground()
        pyautogui.moveTo(*get_screen_pos(*SUBMIT_SLOT), duration=0.1)
        time.sleep(getattr(self, "delay_submit", 300) / 1000.0)
        ensure_minecraft_foreground()
        pyautogui.click()
        time.sleep(1)

    # ─── LOG TAIL ─────────────────────────────────────────────────────
    def tail_log(self):
        last_path = None
        last_pos = 0
        missing_reported = False
        last_challenge = None
        last_challenge_at = 0.0
        last_candidate_check = 0.0

        while not self.is_closing:
            now = time.monotonic()
            if self.auto_detect_log and (now - last_candidate_check > 2.5):
                last_candidate_check = now
                try:
                    newest = find_active_log_path()
                    if newest and newest != self.log_path:
                        cur_mtime = self.log_path.stat().st_mtime if self.log_path.is_file() else 0
                        new_mtime = newest.stat().st_mtime if newest.is_file() else 0
                        if new_mtime > cur_mtime + 1.0:
                            self.log_path = newest
                            self.log_changed = True
                            self.after(0, self.refresh_log_label)
                except Exception:
                    pass

            if not self.is_calibrated:
                time.sleep(0.3)
                continue

            path = self.log_path
            if path != last_path or self.log_changed:
                last_path = path
                self.log_changed = False
                last_pos = path.stat().st_size if path.is_file() else 0
                missing_reported = False

            if not path.is_file():
                if not missing_reported:
                    self.set_status(
                        "Log not found",
                        "Click Choose log or Auto log to find latest.log.",
                        self.RED
                    )
                    missing_reported = True
                time.sleep(0.8)
                continue

            try:
                if path.stat().st_size < last_pos:
                    last_pos = 0
                with path.open("r", encoding="utf-8", errors="ignore") as log:
                    log.seek(last_pos)
                    line = log.readline()
                    if not line:
                        time.sleep(0.1)
                        continue
                    last_pos = log.tell()

                challenge = parse_challenge(line)
                if not challenge:
                    continue

                now = time.monotonic()
                if is_recent_duplicate(
                    challenge, last_challenge, last_challenge_at, now
                ):
                    continue
                last_challenge = challenge
                last_challenge_at = now

                self.is_waiting_event = False
                try:
                    self.solve_and_submit(*challenge)
                    self.set_status(
                        "Active and waiting",
                        "Answer submitted. Waiting for the next challenge.",
                        self.GREEN
                    )

                    # If automine is enabled, execute it 1 second after solving
                    if self.automine_enabled and not self.automine_running:
                        time.sleep(1)
                        self.set_status(
                            "Running Automine",
                            "Challenge solved. Starting Automine…",
                            self.CYAN
                        )
                        self._execute_automine_async()

                except Exception as error:
                    self.set_status("Could not submit answer", str(error), self.RED)
                finally:
                    self.is_waiting_event = True
            except OSError as error:
                self.set_status("Could not read log", str(error), self.RED)
                time.sleep(0.8)


def self_check():
    assert LOGO_ASSET == "imgs/qmath_logo.png"
    assert SUBMIT_SLOT == (2, 2)
    assert parse_challenge("[CHAT] * Solve 448 + 346") == ("448 + 346", 794)
    assert parse_challenge("[Render thread/INFO]: [System] [CHAT] * Solve: 420 - 143") == ("420 - 143", 277)
    assert parse_challenge("[Render thread/INFO]: [System] [CHAT] * Solve: 17 x 11") == ("17 x 11", 187)
    assert parse_challenge("[CHAT] Convert to decimal: 10110") == ("10110 (binary)", 22)
    assert parse_challenge("Solve 1 + 2") is None
    assert parse_challenge("[CHAT] <Player> Solve 1 + 2") is None
    assert parse_challenge("[CHAT] * Solve 1 + 2 extra text") is None
    assert parse_challenge("[CHAT] * Solve 6 \u00d7 7") == ("6 \u00d7 7", 42)
    assert parse_challenge("[CHAT] * Solve 1 / 0") is None
    assert parse_challenge("[CHAT] * Solve 1234567 + 1") is None
    assert parse_challenge("[CHAT] Convert to decimal: " + "1" * 33) is None
    assert is_minecraft_window_title("Minecraft 1.21.8")
    assert is_minecraft_window_title("Minecraft* 1.20.4")
    assert is_minecraft_window_title("Essential - Minecraft 1.20.4")
    assert is_minecraft_window_title("Lunar Client 1.20.4")
    assert not is_minecraft_window_title("Minecraft Launcher")
    assert not is_minecraft_window_title("Notepad")
    assert find_active_log_path().name == "latest.log"
    challenge = ("1 + 1", 2)
    assert is_recent_duplicate(challenge, challenge, 10.0, 11.0)
    assert not is_recent_duplicate(challenge, challenge, 10.0, 13.0)

    input_events = []
    original_title = pyautogui.getActiveWindowTitle
    original_mouse_up = pyautogui.mouseUp
    original_key_release = keyboard.release
    try:
        pyautogui.getActiveWindowTitle = lambda: "Notepad"
        pyautogui.mouseUp = lambda **_kwargs: input_events.append("mouse-up")
        keyboard.release = lambda _key: input_events.append("key-release")
        assert not perform_automine()
        assert input_events == []
    finally:
        pyautogui.getActiveWindowTitle = original_title
        pyautogui.mouseUp = original_mouse_up
        keyboard.release = original_key_release

    if getattr(sys, "frozen", False):
        assert resource_path(LOGO_ASSET).is_file()
        assert resource_path("imgs/qmath.ico").is_file()


if __name__ == "__main__":
    self_check()
    if "--self-test" in sys.argv:
        sys.exit()
    QMathApp().mainloop()
