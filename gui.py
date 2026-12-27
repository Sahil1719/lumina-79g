"""Stage 5: Lightweight dark-themed Tkinter GUI for Acer A715-79G RGB Controller.

Uses only Python stdlib (tkinter, json, pathlib) — zero external dependencies.
Hardware communication happens exclusively inside RGBScheduler's single writer
thread; the GUI polls snapshots gently at 10 Hz.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tkinter as tk
from tkinter import colorchooser, messagebox, ttk

from color_math import RGB
from dchu_bridge import DCHUError, DryRunBridge, IdleRule, InsydeDCHUBridge
from effects import EffectParams, Mode
from scheduler import (
    DEFAULT_UPDATE_HZ,
    MAX_UPDATE_HZ,
    MIN_UPDATE_HZ,
    RGBScheduler,
)
from tray import SystemTray

CONFIG_PATH = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
) / "config.json"

# Dark slate palette
BG = "#12151C"
CARD = "#1B202B"
BORDER = "#2B3344"
TEXT = "#EAF0F8"
MUTED = "#98A4B8"
ACCENT = "#4C9AFF"
GREEN = "#2ECC71"
RED = "#E74C3C"
AMBER = "#F39C12"
INPUT_BG = "#10141B"


def load_saved_config(path: Path = CONFIG_PATH) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(data: dict, path: Path = CONFIG_PATH) -> None:
    try:
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


class RGBControllerApp:
    """Main Tkinter desktop interface."""

    POLL_INTERVAL_MS = 100  # 10 Hz UI refresh (low CPU)

    def __init__(
        self,
        root: tk.Tk,
        scheduler: RGBScheduler,
        auto_start: bool = False,
        config_path: Path | None = CONFIG_PATH,
        enable_tray: bool = True,
        start_hidden: bool = False,
    ) -> None:
        self.root = root
        self.scheduler = scheduler
        self._config_path = config_path
        self._closing = False
        self._hidden = False
        self._notified_tray_once = False
        self._after_id: str | None = None
        self._last_log_tail: tuple[str, ...] = ()
        self._last_tray_state: str | None = None
        self._tray: SystemTray | None = None

        saved = load_saved_config(config_path) if config_path is not None else {}
        self._idle_rule = IdleRule.from_dict(saved.get("idle_rule"))
        self._auto_idle_var = tk.BooleanVar(value=bool(saved.get("auto_idle", True)))
        saved_mode = str(saved.get("mode", Mode.SMOOTH_RAINBOW.value))
        try:
            default_mode = Mode(saved_mode).value
        except ValueError:
            default_mode = Mode.SMOOTH_RAINBOW.value
        self._mode_var = tk.StringVar(value=default_mode)
        initial_hex = str(saved.get("base_color", "#FF0000"))
        try:
            self._base_color = RGB.from_hex(initial_hex)
        except ValueError:
            self._base_color = RGB(255, 0, 0)

        self._hex_var = tk.StringVar(value=self._base_color.to_hex())
        self._breath_period_var = tk.DoubleVar(value=float(saved.get("breath_period_s", 8.0)))
        self._color_period_var = tk.DoubleVar(value=float(saved.get("color_period_s", 24.0)))
        self._max_brt_var = tk.DoubleVar(value=float(saved.get("max_brightness", 73.0)))
        self._min_brt_var = tk.DoubleVar(value=float(saved.get("min_brightness", 3.0)))
        self._hz_var = tk.DoubleVar(value=float(saved.get("update_hz", DEFAULT_UPDATE_HZ)))
        self._lum_balance_var = tk.BooleanVar(value=bool(saved.get("luminance_balance", True)))
        self._restore_on_stop_var = tk.BooleanVar(value=bool(saved.get("restore_on_stop", True)))

        self._configure_window()
        self._build_styles()
        self._build_ui()
        self._sync_params_to_scheduler()
        self.scheduler.set_idle_rule(self._idle_rule, auto_idle=self._auto_idle_var.get())

        if enable_tray:
            self._tray = SystemTray(
                tooltip="Acer Aspire 7 RGB Controller",
                on_open=lambda: self.root.after(0, self.show_from_tray),
                on_start=lambda: self.root.after(0, self.on_start),
                on_stop=lambda: self.root.after(0, self.on_stop),
                on_exit=lambda: self.root.after(0, self.on_exit),
            )
            if not self._tray.start():
                self._tray = None

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        if auto_start:
            self.on_start()

        if start_hidden and self._tray is not None:
            self.hide_to_tray(notify=False)
        else:
            self._poll_status()

    # ------------------------------------------------------------ UI setup --
    def _configure_window(self) -> None:
        title = "Acer Aspire 7 A715-79G — RGB Controller"
        if self.scheduler.bridge.is_dry_run:
            title += " [DRY-RUN]"
        self.root.title(title)
        self.root.configure(bg=BG)
        self.root.geometry("620x770")
        self.root.minsize(560, 690)

    def _build_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=INPUT_BG, background=CARD, foreground=TEXT, bordercolor=BORDER)
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", INPUT_BG)],
            foreground=[("readonly", TEXT)],
            selectbackground=[("readonly", INPUT_BG)],
            selectforeground=[("readonly", TEXT)],
        )
        style.configure("Horizontal.TScale", background=CARD, troughcolor=INPUT_BG)

    def _make_card(self, parent: tk.Widget, title: str) -> tk.Frame:
        outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        outer.pack(fill="x", pady=(0, 10))
        hdr = tk.Label(
            outer,
            text=title,
            bg=CARD,
            fg=MUTED,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        hdr.pack(fill="x", padx=14, pady=(10, 6))
        body = tk.Frame(outer, bg=CARD)
        body.pack(fill="x", padx=14, pady=(0, 12))
        return body

    def _build_ui(self) -> None:
        container = tk.Frame(self.root, bg=BG)
        container.pack(fill="both", expand=True, padx=16, pady=14)

        # Header
        header = tk.Frame(container, bg=BG)
        header.pack(fill="x", pady=(0, 12))

        title_col = tk.Frame(header, bg=BG)
        title_col.pack(side="left", fill="x", expand=True)
        tk.Label(
            title_col,
            text="RGB Breathing Rainbow Controller",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI", 15, "bold"),
            anchor="w",
        ).pack(anchor="w")
        mode_tag = "Dry-Run Simulation" if self.scheduler.bridge.is_dry_run else "Insyde DCHU · SetDCHU_Data(0x67) · Single-Zone"
        tk.Label(
            title_col,
            text=f"Acer Aspire 7 A715-79G  |  {mode_tag}",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        self._status_badge = tk.Label(
            header,
            text="STOPPED",
            bg=BORDER,
            fg=TEXT,
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=5,
        )
        self._status_badge.pack(side="right", anchor="center")

        # Card 1: Live Preview & Lighting Mode
        c1 = self._make_card(container, "LIVE PREVIEW & MODE")
        self._preview_canvas = tk.Canvas(
            c1,
            height=58,
            bg="#000000",
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self._preview_canvas.pack(fill="x", pady=(0, 8))
        self._preview_rect = self._preview_canvas.create_rectangle(0, 0, 1000, 46, fill="#000000", outline="")
        self._brt_bar_bg = self._preview_canvas.create_rectangle(0, 46, 1000, 58, fill=INPUT_BG, outline="")
        self._brt_bar = self._preview_canvas.create_rectangle(0, 46, 0, 58, fill=ACCENT, outline="")
        self._preview_canvas.bind("<Configure>", self._resize_preview)

        self._preview_info = tk.Label(
            c1,
            text="#000000  ·  RGB(0, 0, 0)  ·  Hue 0°  ·  Brightness 0%",
            bg=CARD,
            fg=MUTED,
            font=("Consolas", 9),
            anchor="w",
        )
        self._preview_info.pack(fill="x", pady=(0, 8))

        mode_row = tk.Frame(c1, bg=CARD)
        mode_row.pack(fill="x")
        tk.Label(mode_row, text="Lighting Mode:", bg=CARD, fg=TEXT, font=("Segoe UI", 10)).pack(side="left")
        self._mode_combo = ttk.Combobox(
            mode_row,
            textvariable=self._mode_var,
            values=[m.value for m in Mode],
            state="readonly",
            font=("Segoe UI", 10),
            width=26,
        )
        self._mode_combo.pack(side="right", fill="x", expand=True, padx=(12, 0))
        self._mode_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_param_change())

        # Card 2: Static / Single-Colour Selection
        c2 = self._make_card(container, "COLOUR CONTROLS (STATIC & SINGLE BREATHING)")
        col_row = tk.Frame(c2, bg=CARD)
        col_row.pack(fill="x")

        self._base_swatch = tk.Label(
            col_row,
            width=5,
            bg=self._base_color.to_hex(),
            relief="solid",
            bd=1,
        )
        self._base_swatch.pack(side="left", ipady=6)

        tk.Button(
            col_row,
            text="Pick Colour…",
            command=self._on_pick_colour,
            bg=BORDER,
            fg=TEXT,
            activebackground=ACCENT,
            activeforeground=TEXT,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=5,
            cursor="hand2",
        ).pack(side="left", padx=(10, 14))

        tk.Label(col_row, text="Hex:", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        self._hex_entry = tk.Entry(
            col_row,
            textvariable=self._hex_var,
            width=10,
            bg=INPUT_BG,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightbackground=BORDER,
            highlightthickness=1,
            font=("Consolas", 10),
        )
        self._hex_entry.pack(side="left", padx=(6, 6), ipady=4)
        self._hex_entry.bind("<Return>", lambda _e: self._on_apply_hex())

        tk.Button(
            col_row,
            text="Apply",
            command=self._on_apply_hex,
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground="#357AE8",
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=10,
            pady=5,
            cursor="hand2",
        ).pack(side="left")

        # Card 3: Animation Controls
        c3 = self._make_card(container, "ANIMATION & BRIGHTNESS CONTROLS")

        self._breath_lbl = self._add_slider(
            c3,
            "Breathing Cycle Period",
            self._breath_period_var,
            1.0,
            12.0,
            self._format_breath_label,
        )
        self._color_lbl = self._add_slider(
            c3,
            "Colour Transition Period",
            self._color_period_var,
            4.0,
            60.0,
            self._format_color_label,
        )
        self._max_brt_lbl = self._add_slider(
            c3,
            "Maximum Brightness",
            self._max_brt_var,
            10.0,
            100.0,
            lambda v: f"{v:.0f}%",
        )
        self._min_brt_lbl = self._add_slider(
            c3,
            "Minimum Brightness Floor",
            self._min_brt_var,
            0.0,
            50.0,
            lambda v: f"{v:.0f}%",
        )
        self._hz_lbl = self._add_slider(
            c3,
            "Hardware Update Rate",
            self._hz_var,
            MIN_UPDATE_HZ,
            MAX_UPDATE_HZ,
            lambda v: f"{v:.0f} Hz",
        )

        opts = tk.Frame(c3, bg=CARD)
        opts.pack(fill="x", pady=(6, 0))
        tk.Checkbutton(
            opts,
            text="Luminance Balance (Rec. 709)",
            variable=self._lum_balance_var,
            command=self._on_param_change,
            bg=CARD,
            fg=TEXT,
            selectcolor=INPUT_BG,
            activebackground=CARD,
            activeforeground=TEXT,
            font=("Segoe UI", 9),
        ).pack(side="left")

        tk.Checkbutton(
            opts,
            text="Restore previous colour on Stop",
            variable=self._restore_on_stop_var,
            command=self._on_param_change,
            bg=CARD,
            fg=TEXT,
            selectcolor=INPUT_BG,
            activebackground=CARD,
            activeforeground=TEXT,
            font=("Segoe UI", 9),
        ).pack(side="right")

        idle_row = tk.Frame(c3, bg=CARD)
        idle_row.pack(fill="x", pady=(4, 0))
        tk.Checkbutton(
            idle_row,
            text="Auto-Idle when backlight OFF (Fn+*)",
            variable=self._auto_idle_var,
            command=self._on_param_change,
            bg=CARD,
            fg=TEXT,
            selectcolor=INPUT_BG,
            activebackground=CARD,
            activeforeground=TEXT,
            font=("Segoe UI", 9),
        ).pack(side="left")
        idle_txt = self._idle_rule.describe() if self._idle_rule else "Not calibrated"
        self._idle_status_lbl = tk.Label(
            idle_row,
            text=idle_txt,
            bg=CARD,
            fg=GREEN if self._idle_rule else MUTED,
            font=("Consolas", 8),
        )
        self._idle_status_lbl.pack(side="right")

        # Start / Stop Action Buttons
        btn_row = tk.Frame(container, bg=BG)
        btn_row.pack(fill="x", pady=(2, 10))

        self._start_btn = tk.Button(
            btn_row,
            text="START",
            command=self.on_start,
            bg=GREEN,
            fg="#0B1A10",
            activebackground="#27AE60",
            activeforeground="#0B1A10",
            relief="flat",
            font=("Segoe UI", 11, "bold"),
            pady=9,
            cursor="hand2",
        )
        self._start_btn.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self._stop_btn = tk.Button(
            btn_row,
            text="STOP",
            command=self.on_stop,
            bg=RED,
            fg="#FFFFFF",
            activebackground="#C0392B",
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 11, "bold"),
            pady=9,
            cursor="hand2",
        )
        self._stop_btn.pack(side="right", fill="x", expand=True, padx=(6, 0))

        # Card 4: Hardware Status & Compact Log
        c4 = self._make_card(container, "HARDWARE STATUS & LOG")
        self._telemetry_lbl = tk.Label(
            c4,
            text="Writes: 0  ·  Skipped: 0  ·  Failures: 0  ·  Avg: 0.00 ms  ·  Last RC: —",
            bg=CARD,
            fg=TEXT,
            font=("Consolas", 9),
            anchor="w",
        )
        self._telemetry_lbl.pack(fill="x", pady=(0, 6))

        self._log_text = tk.Text(
            c4,
            height=6,
            bg=INPUT_BG,
            fg=MUTED,
            relief="flat",
            highlightbackground=BORDER,
            highlightthickness=1,
            font=("Consolas", 8),
            state="disabled",
            wrap="word",
        )
        self._log_text.pack(fill="x")

        tk.Label(
            container,
            text="Closing (×) minimizes to the taskbar hidden icons tray and keeps the lighting running. Right-click the tray icon → Exit to quit.",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

    def _add_slider(
        self,
        parent: tk.Widget,
        title: str,
        var: tk.DoubleVar,
        lo: float,
        hi: float,
        formatter,
    ) -> tk.Label:
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=3)
        top = tk.Frame(row, bg=CARD)
        top.pack(fill="x")
        tk.Label(top, text=title, bg=CARD, fg=TEXT, font=("Segoe UI", 9)).pack(side="left")
        val_lbl = tk.Label(
            top,
            text=formatter(var.get()),
            bg=CARD,
            fg=ACCENT,
            font=("Consolas", 9, "bold"),
        )
        val_lbl.pack(side="right")

        def _on_slide(_raw: str) -> None:
            # Keep min brightness <= max brightness live
            if var is self._min_brt_var and self._min_brt_var.get() > self._max_brt_var.get():
                self._min_brt_var.set(self._max_brt_var.get())
            if var is self._max_brt_var and self._max_brt_var.get() < self._min_brt_var.get():
                self._min_brt_var.set(self._max_brt_var.get())
            val_lbl.config(text=formatter(var.get()))
            self._on_param_change()

        scale = ttk.Scale(row, from_=lo, to=hi, orient="horizontal", variable=var, command=_on_slide)
        scale.pack(fill="x", pady=(2, 0))
        return val_lbl

    @staticmethod
    def _format_breath_label(seconds: float) -> str:
        return f"{seconds:.1f} s ({60.0 / max(seconds, 0.1):.1f} breaths/min)"

    @staticmethod
    def _format_color_label(seconds: float) -> str:
        return f"{seconds:.0f} s full 360° loop"

    def _resize_preview(self, event: tk.Event) -> None:
        w = max(1, event.width)
        self._preview_canvas.coords(self._preview_rect, 0, 0, w, 46)
        self._preview_canvas.coords(self._brt_bar_bg, 0, 46, w, 58)

    # ------------------------------------------------------------ actions --
    def _build_params(self) -> EffectParams:
        return EffectParams(
            mode=Mode(self._mode_var.get()),
            base_color=self._base_color,
            breath_period_s=round(self._breath_period_var.get(), 2),
            color_period_s=round(self._color_period_var.get(), 1),
            min_brightness=self._min_brt_var.get() / 100.0,
            max_brightness=self._max_brt_var.get() / 100.0,
            luminance_balance=self._lum_balance_var.get(),
        )

    def _sync_params_to_scheduler(self) -> None:
        self.scheduler.update_params(self._build_params())
        self.scheduler.set_update_hz(round(self._hz_var.get()))
        self.scheduler.set_auto_idle(bool(self._auto_idle_var.get()))

    def _persist_config(self) -> None:
        if self._config_path is None:
            return
        data = {
            "mode": self._mode_var.get(),
            "base_color": self._base_color.to_hex(),
            "breath_period_s": round(self._breath_period_var.get(), 2),
            "color_period_s": round(self._color_period_var.get(), 1),
            "min_brightness": round(self._min_brt_var.get(), 1),
            "max_brightness": round(self._max_brt_var.get(), 1),
            "update_hz": round(self._hz_var.get()),
            "luminance_balance": bool(self._lum_balance_var.get()),
            "restore_on_stop": bool(self._restore_on_stop_var.get()),
            "auto_idle": bool(self._auto_idle_var.get()),
        }
        if self._idle_rule is not None:
            data["idle_rule"] = self._idle_rule.to_dict()
        save_config(data, path=self._config_path)

    def _on_param_change(self) -> None:
        self._sync_params_to_scheduler()
        self._max_brt_lbl.config(text=f"{self._max_brt_var.get():.0f}%")
        self._min_brt_lbl.config(text=f"{self._min_brt_var.get():.0f}%")

    def _on_pick_colour(self) -> None:
        chosen = colorchooser.askcolor(color=self._base_color.to_hex(), title="Select Keyboard Colour")
        if chosen and chosen[1]:
            self._base_color = RGB.from_hex(chosen[1])
            self._hex_var.set(self._base_color.to_hex())
            self._base_swatch.config(bg=self._base_color.to_hex())
            self._on_param_change()

    def _on_apply_hex(self) -> None:
        try:
            rgb = RGB.from_hex(self._hex_var.get())
        except ValueError as exc:
            messagebox.showerror("Invalid Hex Colour", str(exc))
            return
        self._base_color = rgb
        self._hex_var.set(rgb.to_hex())
        self._base_swatch.config(bg=rgb.to_hex())
        self._on_param_change()

    def on_start(self) -> None:
        self._on_param_change()
        self.scheduler.start()
        self._persist_config()

    def on_stop(self) -> None:
        self.scheduler.stop(restore=self._restore_on_stop_var.get())
        self._persist_config()

    def _poll_status(self) -> None:
        if self._closing or self._hidden:
            self._after_id = None
            return
        snap = self.scheduler.snapshot()

        if snap.state == "RUNNING":
            badge_bg = AMBER if snap.is_dry_run else GREEN
            badge_fg = "#0B1A10"
            badge_txt = "DRY-RUN" if snap.is_dry_run else "RUNNING"
        elif snap.state == "IDLE":
            badge_bg = AMBER
            badge_fg = "#1A1200"
            badge_txt = "IDLE"
        elif snap.state == "HALTED":
            badge_bg = RED
            badge_fg = "#FFFFFF"
            badge_txt = "HALTED"
        else:
            badge_bg = BORDER
            badge_fg = TEXT
            badge_txt = "STOPPED"
        self._status_badge.config(text=badge_txt, bg=badge_bg, fg=badge_fg)

        if self._tray is not None and snap.state != self._last_tray_state:
            self._last_tray_state = snap.state
            tip = (
                "Acer A715 RGB — IDLE (Backlight OFF)"
                if snap.state == "IDLE"
                else f"Acer A715 RGB — {badge_txt}"
            )
            self._tray.set_tooltip(tip)

        hex_col = snap.current_rgb.to_hex()
        w = max(1, self._preview_canvas.winfo_width())
        self._preview_canvas.itemconfig(
            self._preview_rect, fill="#0D1016" if snap.state == "IDLE" else hex_col
        )
        bar_w = 0 if snap.state == "IDLE" else int(round(w * max(0.0, min(snap.brightness, 1.0))))
        self._preview_canvas.coords(self._brt_bar, 0, 46, bar_w, 58)
        self._preview_canvas.itemconfig(self._brt_bar, fill=ACCENT if snap.state == "RUNNING" else BORDER)

        if snap.state == "IDLE":
            self._preview_info.config(
                text="IDLE — backlight OFF detected (0 animation math, 0 HW writes, polling 0.5 s)"
            )
        else:
            self._preview_info.config(
                text=(
                    f"{hex_col}  ·  RGB({snap.current_rgb.r}, {snap.current_rgb.g}, {snap.current_rgb.b})  "
                    f"·  Hue {snap.hue_deg:5.1f}°  ·  Brightness {snap.brightness * 100.0:4.1f}%"
                )
            )

        rc_txt = f"0x{snap.last_rc:02X}" if snap.last_rc is not None else "—"
        self._telemetry_lbl.config(
            text=(
                f"Writes: {snap.writes}  ·  Skipped: {snap.skipped_duplicates}  ·  "
                f"Failures: {snap.failures}  ·  Avg: {snap.avg_latency_ms:.2f} ms  ·  RC: {rc_txt}"
            )
        )

        tail = tuple(self.scheduler.log_ring)[-12:]
        if tail != self._last_log_tail:
            self._last_log_tail = tail
            self._log_text.config(state="normal")
            self._log_text.delete("1.0", "end")
            self._log_text.insert("end", "\n".join(tail))
            self._log_text.see("end")
            self._log_text.config(state="disabled")

        self._after_id = self.root.after(self.POLL_INTERVAL_MS, self._poll_status)

    def hide_to_tray(self, notify: bool = True) -> None:
        """Hide the GUI window while keeping the RGB animation running."""
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        self._hidden = True
        self._persist_config()
        self.root.withdraw()
        if notify and self._tray is not None and not self._notified_tray_once:
            self._notified_tray_once = True
            self._tray.notify(
                "Acer A715 RGB Controller",
                "Still running in the background. Click the tray icon in hidden icons to reopen.",
            )

    def show_from_tray(self) -> None:
        """Restore and focus the GUI window from the system tray."""
        if self._closing:
            return
        self._hidden = False
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        try:
            self.root.focus_force()
        except Exception:
            pass
        if self._after_id is None:
            self._poll_status()

    def _on_close(self) -> None:
        """Close button hides to tray if available; otherwise exits cleanly."""
        if self._tray is not None:
            self.hide_to_tray(notify=True)
        else:
            self.on_exit()

    def on_exit(self) -> None:
        """Stop hardware writes, remove tray icon, and terminate the app."""
        if self._closing:
            return
        self._closing = True
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        self._persist_config()
        if self._tray is not None:
            self._tray.stop()
            self._tray = None
        self.scheduler.stop(restore=self._restore_on_stop_var.get())
        self.root.destroy()


def launch_gui(dry_run: bool = False, auto_start: bool = False, start_hidden: bool = False) -> int:
    if dry_run:
        bridge = DryRunBridge()
    else:
        try:
            bridge = InsydeDCHUBridge()
        except DCHUError as exc:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("Insyde DCHU Error", str(exc))
            root.destroy()
            return 1

    scheduler = RGBScheduler(bridge)
    scheduler.capture_baseline()

    root = tk.Tk()
    if start_hidden:
        # Hide immediately before constructing widgets so no window flashes at boot.
        root.withdraw()
    RGBControllerApp(root, scheduler, auto_start=auto_start, start_hidden=start_hidden)
    root.mainloop()
    return 0
