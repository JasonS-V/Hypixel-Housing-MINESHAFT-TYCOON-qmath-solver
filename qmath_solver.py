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
SUBMIT_SLOT = (2, 5)
CALIBRATION = {"x1": 0, "y1": 0, "dx": 0, "dy": 0}

def resource_path(relative_path):
    return Path(getattr(sys, "_MEIPASS", APP_DIR)) / relative_path


def is_minecraft_window_title(title):
    normalized = (title or "").casefold()
    return "minecraft" in normalized and "launcher" not in normalized


def ensure_minecraft_foreground():
    if not is_minecraft_window_title(pyautogui.getActiveWindowTitle()):
        raise RuntimeError("Minecraft debe ser la ventana activa")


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
    raise ValueError(f"Operador no compatible: {op}")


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
        return f"{binary} (binario)", int(binary, 2)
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
        self.geometry(f"560x{self.BASE_HEIGHT}")
        self.resizable(False, False)
        self.configure(fg_color=self.BG)
        self.protocol("WM_DELETE_WINDOW", self.close_app)

        try:
            self.iconbitmap(resource_path("imgs/qmath.ico"))
        except Exception:
            pass

        self.log_path = DEFAULT_LOG_PATH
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
            "delay_submit": 300
        }
        self.load_config()

        self.build_ui()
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
            text = "Activado" if self.automine_enabled else "Desactivado"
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
                        "Automine ejecutado",
                        "Click mantenido + F3+T completado correctamente.",
                        self.GREEN
                    ))
                else:
                    self.after(0, lambda: self.set_status(
                        "Error en Automine",
                        "Verifica que Minecraft sea la ventana activa.",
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
                    text="Ejecutando…", text_color=self.ORANGE
                )
            else:
                self.automine_activity_lbl.configure(
                    text="✓ Listo", text_color=self.GREEN
                )
        # Update automine tab status card
        if hasattr(self, "automine_status_title"):
            if running:
                self.automine_status_dot.configure(text_color=self.ORANGE)
                self.automine_status_title.configure(text="Ejecutando…")
                self.automine_status_detail.configure(text="Click + F3+T en progreso…")
            else:
                self.automine_status_dot.configure(text_color=self.GREEN)
                self.automine_status_title.configure(text="Completado")
                self.automine_status_detail.configure(text="Listo para ejecutar de nuevo.")

    # ─── BUILD UI ─────────────────────────────────────────────────────
    def build_ui(self):
        # ── Header (outside tabs) ──
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=24, pady=(16, 6))

        logo = Image.open(resource_path(LOGO_ASSET))
        self.logo_image = ctk.CTkImage(light_image=logo, dark_image=logo, size=(52, 52))
        ctk.CTkLabel(header, text="", image=self.logo_image).pack(side="left", padx=(0, 12))

        title_box = ctk.CTkFrame(header, fg_color="transparent")
        title_box.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            title_box, text="QMath Solver", anchor="w",
            font=("Segoe UI", 22, "bold"), text_color="#F3F7FB"
        ).pack(fill="x")
        ctk.CTkLabel(
            title_box, text="Retos de Minecraft · Automine", anchor="w",
            font=("Segoe UI", 11), text_color=self.MUTED
        ).pack(fill="x", pady=(2, 0))

        # ── Tabview ──
        self.tabview = ctk.CTkTabview(
            self, fg_color=self.BG, corner_radius=10,
            segmented_button_fg_color=self.CARD,
            segmented_button_selected_color="#087FA5",
            segmented_button_selected_hover_color="#0A95BE",
            segmented_button_unselected_color=self.CARD,
            segmented_button_unselected_hover_color=self.CARD_HOVER,
        )
        self.tabview.pack(fill="both", expand=True, padx=18, pady=(2, 12))

        tab_qmath = self.tabview.add("Resolver")
        tab_automine = self.tabview.add("Automine")

        self._build_qmath_tab(tab_qmath)
        self._build_automine_tab(tab_automine)

    # ─── QMATH SOLVE TAB ─────────────────────────────────────────────
    def _build_qmath_tab(self, parent):
        container = ctk.CTkScrollableFrame(
            parent, fg_color="transparent", corner_radius=0,
            scrollbar_button_color=self.CARD, scrollbar_button_hover_color=self.CARD_HOVER
        )
        container.pack(fill="both", expand=True)

        # ── Status card ──
        status_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        status_card.pack(fill="x", pady=(4, 6))
        status_row = ctk.CTkFrame(status_card, fg_color="transparent")
        status_row.pack(fill="x", padx=16, pady=(10, 2))
        self.status_dot = ctk.CTkLabel(
            status_row, text="●", width=20, font=("Segoe UI", 16), text_color=self.ORANGE
        )
        self.status_dot.pack(side="left", padx=(0, 8))
        self.status_title = ctk.CTkLabel(
            status_row, text="Falta calibrar", anchor="w",
            font=("Segoe UI", 15, "bold"), text_color="#F3F7FB"
        )
        self.status_title.pack(side="left", fill="x", expand=True)
        self.status_detail = ctk.CTkLabel(
            status_card,
            text="Calibra la cuadrícula para comenzar.",
            anchor="w", justify="left", wraplength=430,
            font=("Segoe UI", 11), text_color=self.MUTED
        )
        self.status_detail.pack(fill="x", padx=16, pady=(0, 10))

        # ── Automine switch inside Qmath Solve ──
        automine_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        automine_card.pack(fill="x", pady=(0, 6))
        am_row = ctk.CTkFrame(automine_card, fg_color="transparent")
        am_row.pack(fill="x", padx=16, pady=10)

        am_left = ctk.CTkFrame(am_row, fg_color="transparent")
        am_left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            am_left, text="⛏  Automine", anchor="w",
            font=("Segoe UI", 13, "bold"), text_color="#F3F7FB"
        ).pack(fill="x")
        self.qmath_automine_label = ctk.CTkLabel(
            am_left, text="Desactivado", anchor="w",
            font=("Segoe UI", 10), text_color=self.MUTED
        )
        self.qmath_automine_label.pack(fill="x", pady=(2, 0))

        self.qmath_automine_switch = ctk.CTkSwitch(
            am_row, text="", width=50,
            command=self._on_qmath_automine_switch,
            progress_color=self.GREEN,
            button_color="#F3F7FB",
            button_hover_color="#D6E0EA",
            fg_color=self.SWITCH_OFF
        )
        self.qmath_automine_switch.pack(side="right", padx=(10, 0))

        ctk.CTkLabel(
            automine_card,
            text="Después de resolver: click mantenido + F3+T.",
            anchor="w", justify="left", wraplength=430,
            font=("Segoe UI", 10), text_color=self.MUTED
        ).pack(fill="x", padx=16, pady=(0, 10))

        # ── Calibration guide ──
        guide = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        guide.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(
            guide, text="CALIBRACIÓN", anchor="w",
            font=("Segoe UI", 10, "bold"), text_color=self.CYAN
        ).pack(fill="x", padx=16, pady=(10, 6))
        ctk.CTkLabel(
            guide,
            text="1   Centro arriba-izquierda  ·  1,1\n"
                 "2   Centro abajo-derecha  ·  9,6\n\n"
                 "Pulsa C en cada punto con /qmath abierto.",
            anchor="w", justify="left", font=("Segoe UI", 11), text_color="#D6E0EA"
        ).pack(fill="x", padx=16, pady=(0, 10))

        # ── Action buttons ──
        actions = ctk.CTkFrame(container, fg_color="transparent")
        actions.pack(fill="x", pady=(0, 6))
        self.calib_btn = ctk.CTkButton(
            actions, text="Calibrar", height=38, corner_radius=9,
            command=self.start_calibration, font=("Segoe UI", 13, "bold"),
            fg_color="#087FA5", hover_color="#0A95BE"
        )
        self.calib_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkButton(
            actions, text="Cambiar log", width=112, height=38, corner_radius=9,
            command=self.select_log, font=("Segoe UI", 13, "bold"),
            fg_color="#24364A", hover_color="#30465E"
        ).pack(side="left")

        # ── Settings (collapsible) ──
        settings_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        settings_card.pack(fill="x", pady=(0, 6))

        self.settings_visible = False
        self.settings_content = ctk.CTkFrame(settings_card, fg_color="transparent")

        def toggle_settings():
            self.settings_visible = not self.settings_visible
            if self.settings_visible:
                self.settings_toggle_btn.configure(text="▼ Retrasos")
                self.settings_content.pack(fill="x", padx=0, pady=(0, 5))
            else:
                self.settings_toggle_btn.configure(text="▶ Retrasos")
                self.settings_content.pack_forget()

        self.settings_toggle_btn = ctk.CTkButton(
            settings_card, text="▶ Retrasos", anchor="w",
            font=("Segoe UI", 10, "bold"), text_color=self.CYAN,
            fg_color="transparent", hover_color=self.CARD_HOVER, corner_radius=10,
            command=toggle_settings
        )
        self.settings_toggle_btn.pack(fill="x", padx=8, pady=8)

        def create_slider(parent_frame, label_text, attr_name, default_val, min_val, max_val):
            row = ctk.CTkFrame(parent_frame, fg_color="transparent")
            row.pack(fill="x", padx=16, pady=4)
            lbl = ctk.CTkLabel(
                row, text=label_text, width=120, anchor="w",
                font=("Segoe UI", 11), text_color="#F3F7FB"
            )
            lbl.pack(side="left")
            val_lbl = ctk.CTkLabel(
                row, text=f"{default_val} ms", width=60, anchor="e",
                font=("Segoe UI", 11, "bold"), text_color=self.ORANGE
            )
            val_lbl.pack(side="right")
            slider = ctk.CTkSlider(
                row, from_=min_val, to=max_val,
                number_of_steps=int((max_val - min_val) / 50),
                button_color=self.CYAN, button_hover_color="#087FA5",
                progress_color=self.CYAN
            )
            slider.set(default_val)
            slider.pack(side="left", fill="x", expand=True, padx=10)

            def on_change(value, attr=attr_name, v_lbl=val_lbl):
                val = int(value)
                setattr(self, attr, val)
                v_lbl.configure(text=f"{val} ms")

            slider.configure(command=on_change)
            setattr(self, attr_name, default_val)

        create_slider(self.settings_content, "Abrir chat (T)", "delay_chat",
                       self.config.get("delay_chat", 200), 50, 2000)
        create_slider(self.settings_content, "Comando /qmath", "delay_cmd",
                       self.config.get("delay_cmd", 800), 100, 3000)
        create_slider(self.settings_content, "Click dígito", "delay_digit",
                       self.config.get("delay_digit", 500), 50, 2000)
        create_slider(self.settings_content, "Click enviar", "delay_submit",
                       self.config.get("delay_submit", 300), 50, 2000)

        ctk.CTkButton(
            self.settings_content, text="Guardar", width=108, height=32, corner_radius=8,
            command=self.save_config, font=("Segoe UI", 11, "bold"),
            fg_color="#087FA5", hover_color="#0A95BE"
        ).pack(pady=(5, 10))

        # ── Last event card ──
        event_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        event_card.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            event_card, text="ÚLTIMO RETO", anchor="w",
            font=("Segoe UI", 10, "bold"), text_color=self.CYAN
        ).pack(fill="x", padx=16, pady=(10, 2))
        self.last_event_lbl = ctk.CTkLabel(
            event_card, text="Sin retos todavía", anchor="w",
            font=("Segoe UI", 13, "bold"), text_color="#F3F7FB"
        )
        self.last_event_lbl.pack(fill="x", padx=16)
        self.log_lbl = ctk.CTkLabel(
            event_card, text="", anchor="w", wraplength=430,
            font=("Segoe UI", 10), text_color=self.MUTED
        )
        self.log_lbl.pack(fill="x", padx=16, pady=(3, 10))

    # ─── AUTOMINE TAB ─────────────────────────────────────────────────
    def _build_automine_tab(self, parent):
        container = ctk.CTkFrame(parent, fg_color="transparent")
        container.pack(fill="both", expand=True)

        # ── Main info card ──
        toggle_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        toggle_card.pack(fill="x", pady=(4, 8))

        toggle_header = ctk.CTkFrame(toggle_card, fg_color="transparent")
        toggle_header.pack(fill="x", padx=16, pady=(12, 4))

        ctk.CTkLabel(
            toggle_header, text="⛏", font=("Segoe UI", 23),
            text_color=self.PURPLE
        ).pack(side="left", padx=(0, 12))

        toggle_text = ctk.CTkFrame(toggle_header, fg_color="transparent")
        toggle_text.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            toggle_text, text="Automine", anchor="w",
            font=("Segoe UI", 18, "bold"), text_color="#F3F7FB"
        ).pack(fill="x")
        ctk.CTkLabel(
            toggle_text, text="Click + F3+T", anchor="w",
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
            hotkey_row, text="Atajo para ejecutar una vez", anchor="w",
            font=("Segoe UI", 11), text_color=self.MUTED
        ).pack(side="left", padx=(10, 0))

        # ── Status card ──
        status_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        status_card.pack(fill="x", pady=(0, 8))
        status_row = ctk.CTkFrame(status_card, fg_color="transparent")
        status_row.pack(fill="x", padx=16, pady=(10, 2))
        self.automine_status_dot = ctk.CTkLabel(
            status_row, text="●", width=20, font=("Segoe UI", 16),
            text_color=self.MUTED
        )
        self.automine_status_dot.pack(side="left", padx=(0, 8))
        self.automine_status_title = ctk.CTkLabel(
            status_row, text="Listo", anchor="w",
            font=("Segoe UI", 15, "bold"), text_color="#F3F7FB"
        )
        self.automine_status_title.pack(side="left", fill="x", expand=True)
        self.automine_status_detail = ctk.CTkLabel(
            status_card,
            text="Listo para ejecutar.",
            anchor="w", justify="left", wraplength=430,
            font=("Segoe UI", 11), text_color=self.MUTED
        )
        self.automine_status_detail.pack(fill="x", padx=16, pady=(0, 10))

        # ── Activity indicator ──
        activity_card = ctk.CTkFrame(container, fg_color=self.CARD, corner_radius=10)
        activity_card.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            activity_card, text="ACTIVIDAD", anchor="w",
            font=("Segoe UI", 10, "bold"), text_color=self.CYAN
        ).pack(fill="x", padx=16, pady=(10, 2))
        self.automine_activity_lbl = ctk.CTkLabel(
            activity_card, text="Sin actividad", anchor="w",
            font=("Segoe UI", 12, "bold"), text_color=self.MUTED
        )
        self.automine_activity_lbl.pack(fill="x", padx=16, pady=(0, 5))

        # ── Run manually button ──
        self.manual_automine_btn = ctk.CTkButton(
            activity_card, text="Ejecutar ahora", height=36, corner_radius=8,
            command=self._manual_automine, font=("Segoe UI", 12, "bold"),
            fg_color="#24364A", hover_color="#30465E"
        )
        self.manual_automine_btn.pack(padx=16, pady=(4, 10))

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
                    # Restore automine state if saved
                    if "automine_enabled" in data:
                        self.automine_enabled = data["automine_enabled"]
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
            }
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=4)
            self.set_status(
                "Configuración guardada",
                "Los retrasos se guardaron correctamente.", self.GREEN
            )
        except Exception as e:
            self.set_status("Error al guardar", str(e), self.RED)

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
        label = f"{'Registro conectado' if connected else 'Registro no encontrado'}  ·  {self.log_path.name}"
        self.log_lbl.configure(text=label, text_color=self.MUTED if connected else self.RED)

    def select_log(self):
        selected = filedialog.askopenfilename(
            title="Selecciona latest.log",
            filetypes=[("Registro de Minecraft", "*.log"), ("Todos", "*.*")]
        )
        if selected:
            self.log_path = Path(selected)
            self.log_changed = True
            self.refresh_log_label()
            self.set_status(
                "Archivo conectado",
                "Ahora calibra la cuadrícula para empezar.", self.CYAN
            )

    # ─── CALIBRATION ──────────────────────────────────────────────────
    def start_calibration(self):
        self.calib_btn.configure(state="disabled")
        self.is_waiting_event = False
        threading.Thread(target=self.calibration_process, daemon=True).start()

    @staticmethod
    def capture_c_position():
        keyboard.wait("c")
        position = pyautogui.position()
        while keyboard.is_pressed("c"):
            time.sleep(0.05)
        return position

    def calibration_process(self):
        try:
            self.set_status(
                "Paso 1 de 2",
                "Pon el cursor en el CENTRO de la casilla 1,1 y presiona C.",
                self.ORANGE
            )
            x1, y1 = self.capture_c_position()
            self.set_status(
                "Paso 2 de 2",
                "Pon el cursor en el CENTRO de la casilla 9,6 y presiona C.",
                self.ORANGE
            )
            x9, y6 = self.capture_c_position()
            if x9 <= x1 or y6 <= y1 or (x9 - x1) < 80 or (y6 - y1) < 50:
                raise ValueError("Los puntos deben ir de arriba-izquierda a abajo-derecha")

            CALIBRATION.update(x1=x1, y1=y1, dx=(x9 - x1) / 8, dy=(y6 - y1) / 5)
            self.is_calibrated = True
            self.is_waiting_event = True
            self.set_status(
                "Activo y esperando",
                "El registro está conectado. Puedes volver al juego.",
                self.GREEN
            )

            # If automine is enabled, execute it after calibration
            if self.automine_enabled and not self.automine_running:
                time.sleep(0.5)
                self.set_status(
                    "Ejecutando Automine",
                    "Calibración completada. Iniciando automine…",
                    self.CYAN
                )
                time.sleep(0.5)
                self._execute_automine_async()

        except Exception as error:
            self.set_status("No se pudo calibrar", str(error), self.RED)
        finally:
            self.after(0, lambda: self.calib_btn.configure(state="normal", text="Recalibrar"))

    # ─── SOLVE & SUBMIT ──────────────────────────────────────────────
    def solve_and_submit(self, expression, answer):
        if answer < 0:
            raise ValueError("El teclado de /qmath no permite respuestas negativas")

        answer_str = str(answer)
        if len(answer_str) > MAX_ANSWER_DIGITS:
            raise ValueError("La respuesta supera el límite de seguridad")
        self.set_status(
            "Reto detectado",
            f"{expression} = {answer_str}. Enviando respuesta…",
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

        while not self.is_closing:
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
                        "No encuentro el registro",
                        "Pulsa Cambiar log y selecciona latest.log.",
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
                        "Activo y esperando",
                        "Respuesta enviada. Esperando el próximo reto.",
                        self.GREEN
                    )

                    # If automine is enabled, execute it 1 second after solving
                    if self.automine_enabled and not self.automine_running:
                        time.sleep(1)
                        self.set_status(
                            "Ejecutando Automine",
                            "Reto resuelto. Iniciando automine…",
                            self.CYAN
                        )
                        self._execute_automine_async()

                except Exception as error:
                    self.set_status("Error al responder", str(error), self.RED)
                finally:
                    self.is_waiting_event = True
            except OSError as error:
                self.set_status("Error al leer el registro", str(error), self.RED)
                time.sleep(0.8)


def self_check():
    assert LOGO_ASSET == "imgs/qmath_logo.png"
    assert parse_challenge("[CHAT] * Solve 448 + 346") == ("448 + 346", 794)
    assert parse_challenge("[CHAT] Convert to decimal: 10110") == ("10110 (binario)", 22)
    assert parse_challenge("Solve 1 + 2") is None
    assert parse_challenge("[CHAT] <Player> Solve 1 + 2") is None
    assert parse_challenge("[CHAT] * Solve 1 + 2 texto extra") is None
    assert parse_challenge("[CHAT] * Solve 6 \u00d7 7") == ("6 \u00d7 7", 42)
    assert parse_challenge("[CHAT] * Solve 1 / 0") is None
    assert parse_challenge("[CHAT] * Solve 1234567 + 1") is None
    assert parse_challenge("[CHAT] Convert to decimal: " + "1" * 33) is None
    assert is_minecraft_window_title("Minecraft 1.21.8")
    assert not is_minecraft_window_title("Minecraft Launcher")
    assert not is_minecraft_window_title("Bloc de notas")
    challenge = ("1 + 1", 2)
    assert is_recent_duplicate(challenge, challenge, 10.0, 11.0)
    assert not is_recent_duplicate(challenge, challenge, 10.0, 13.0)

    input_events = []
    original_title = pyautogui.getActiveWindowTitle
    original_mouse_up = pyautogui.mouseUp
    original_key_release = keyboard.release
    try:
        pyautogui.getActiveWindowTitle = lambda: "Bloc de notas"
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
