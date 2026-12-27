"""Stage 3: Single dedicated rate-limited hardware writer & animation scheduler.

Architecture:
- ONE background thread owns both the AnimationEngine clock and DCHU writes.
- Rate-limited to a conservative update rate (default 20 Hz, max 25 Hz).
- Skips duplicate RGB writes (saves ACPI/EC traffic at breath crests/troughs).
- Validates every return code; halts immediately after 3 consecutive failures.
- Stops cleanly and promptly when stop() is called, optionally restoring the
  baseline RGB colour (unless halted due to hardware errors).
- Thread-safe snapshots let the Tkinter GUI poll status at low frequency (10 Hz)
  with zero blocking and minimal CPU usage.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading
import time

from color_math import RGB
from dchu_bridge import BaselineSettings, DCHUError, IdleRule, KeyboardBridge
from effects import AnimationEngine, EffectParams, FrameState, Mode

DEFAULT_UPDATE_HZ = 20.0
MIN_UPDATE_HZ = 5.0
MAX_UPDATE_HZ = 25.0
MAX_CONSECUTIVE_FAILURES = 3
DEFAULT_IDLE_POLL_S = 0.5  # Twice per second (~0.01% CPU) when probing backlight state

LOG_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
) / "logs"


def configure_logger(log_dir: Path = LOG_DIR) -> tuple[logging.Logger, deque[str]]:
    """Configure rotating file logger + bounded in-memory ring buffer for GUI."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "rgb_controller.log"

    logger = logging.getLogger("acer_rgb")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    ring: deque[str] = deque(maxlen=200)

    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")
        fh = RotatingFileHandler(
            log_path, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        logger.addHandler(fh)

    class _RingHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
            ring.append(f"[{ts}] {record.levelname}: {record.getMessage()}")

    # Replace any previous ring handler from re-instantiations
    logger.handlers = [h for h in logger.handlers if not isinstance(h, _RingHandler)]
    logger.addHandler(_RingHandler())
    return logger, ring


@dataclass(frozen=True)
class SchedulerSnapshot:
    state: str                 # "STOPPED" | "RUNNING" | "IDLE" | "HALTED"
    is_dry_run: bool
    dll_path: str
    current_rgb: RGB
    hue_deg: float
    brightness: float
    mode: Mode
    writes: int
    skipped_duplicates: int
    failures: int
    consecutive_failures: int
    avg_latency_ms: float
    last_rc: int | None
    last_error: str | None
    elapsed_s: float
    update_hz: float
    baseline_note: str
    idle_transitions: int
    auto_idle_enabled: bool
    idle_rule_desc: str


class RGBScheduler:
    """Owns the single writer thread for driving the Acer A715-79G keyboard."""

    def __init__(
        self,
        bridge: KeyboardBridge,
        initial_params: EffectParams | None = None,
        update_hz: float = DEFAULT_UPDATE_HZ,
        logger: logging.Logger | None = None,
        idle_rule: IdleRule | None = None,
        auto_idle: bool = True,
        idle_poll_s: float = DEFAULT_IDLE_POLL_S,
    ) -> None:
        self.bridge = bridge
        if logger is None:
            self._logger, self.log_ring = configure_logger()
        else:
            self._logger = logger
            self.log_ring = deque(maxlen=200)

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._params = (initial_params or EffectParams()).sanitized()
        self._update_hz = max(MIN_UPDATE_HZ, min(float(update_hz), MAX_UPDATE_HZ))
        self._engine = AnimationEngine()

        self._idle_rule: IdleRule | None = idle_rule
        self._auto_idle = bool(auto_idle)
        self._idle_poll_s = max(0.15, min(float(idle_poll_s), 5.0))
        self._idle_transitions = 0

        self._state = "STOPPED"
        self._last_frame = FrameState(
            rgb=RGB(0, 0, 0),
            hue_deg=0.0,
            brightness=0.0,
            breath_wave=0.0,
            elapsed_s=0.0,
            mode=self._params.mode,
        )
        self._baseline: BaselineSettings | None = None
        self._restore_rgb: RGB | None = None

        self._writes = 0
        self._skipped_duplicates = 0
        self._failures = 0
        self._consecutive_failures = 0
        self._latency_sum_ms = 0.0
        self._last_rc: int | None = None
        self._last_error: str | None = None

    def set_idle_rule(self, rule: IdleRule | None, auto_idle: bool | None = None) -> None:
        with self._lock:
            self._idle_rule = rule
            if auto_idle is not None:
                self._auto_idle = bool(auto_idle)

    def set_auto_idle(self, enabled: bool) -> None:
        with self._lock:
            self._auto_idle = bool(enabled)

    def get_idle_rule(self) -> IdleRule | None:
        with self._lock:
            return self._idle_rule

    def _is_backlight_off(self) -> bool:
        """Read-only backlight check. Returns False if no verified rule is configured."""
        with self._lock:
            if not self._auto_idle or self._idle_rule is None:
                return False
            rule = self._idle_rule
        try:
            val = self.bridge.read_byte(rule.page, rule.offset)
            return rule.matches_off(val)
        except Exception as exc:
            # Never stall/halt lighting on an optional idle probe read issue; just log once.
            self._logger.warning("Backlight idle probe read failed: %s", exc)
            return False

    # ------------------------------------------------------------ settings --
    def capture_baseline(self) -> BaselineSettings | None:
        """Read-only baseline capture from ReadAppSettings (called once at startup)."""
        try:
            base = self.bridge.read_baseline()
            with self._lock:
                self._baseline = base
                if self._restore_rgb is None and base.restore_candidate is not None:
                    self._restore_rgb = base.restore_candidate
            self._logger.info(
                "Baseline read: mode=0x%s, 0x50..0x53=%s, restore_candidate=%s",
                f"{base.mode_byte:02X}" if base.mode_byte is not None else "?",
                [f"0x{b:02X}" for b in base.raw_0x50_0x53],
                base.restore_candidate.to_hex() if base.restore_candidate else "None",
            )
            return base
        except Exception as exc:
            self._logger.warning("Could not read baseline settings: %s", exc)
            return None

    def set_restore_rgb(self, rgb: RGB | None) -> None:
        with self._lock:
            self._restore_rgb = rgb

    def update_params(self, params: EffectParams) -> None:
        """Update live effect parameters without causing phase jumps."""
        clean = params.sanitized()
        with self._lock:
            self._params = clean

    def get_params(self) -> EffectParams:
        with self._lock:
            return self._params

    def set_update_hz(self, hz: float) -> None:
        with self._lock:
            self._update_hz = max(MIN_UPDATE_HZ, min(float(hz), MAX_UPDATE_HZ))

    def snapshot(self) -> SchedulerSnapshot:
        with self._lock:
            avg_ms = (self._latency_sum_ms / self._writes) if self._writes else 0.0
            note = self._baseline.note if self._baseline else "Baseline not read yet."
            rule_desc = (
                self._idle_rule.describe() if self._idle_rule is not None else "Not calibrated"
            )
            return SchedulerSnapshot(
                state=self._state,
                is_dry_run=self.bridge.is_dry_run,
                dll_path=self.bridge.dll_path,
                current_rgb=self._last_frame.rgb,
                hue_deg=self._last_frame.hue_deg,
                brightness=self._last_frame.brightness,
                mode=self._last_frame.mode,
                writes=self._writes,
                skipped_duplicates=self._skipped_duplicates,
                failures=self._failures,
                consecutive_failures=self._consecutive_failures,
                avg_latency_ms=avg_ms,
                last_rc=self._last_rc,
                last_error=self._last_error,
                elapsed_s=self._last_frame.elapsed_s,
                update_hz=self._update_hz,
                baseline_note=note,
                idle_transitions=self._idle_transitions,
                auto_idle_enabled=self._auto_idle,
                idle_rule_desc=rule_desc,
            )

    def is_running(self) -> bool:
        with self._lock:
            return self._state in ("RUNNING", "IDLE")

    # ------------------------------------------------------------ lifecycle --
    def start(self) -> None:
        """Start the single animation + hardware writer thread (idempotent)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._engine.reset()
            self._consecutive_failures = 0
            self._last_error = None
            self._state = "RUNNING"
            mode_name = self._params.mode.value
            hz = self._update_hz
            self._thread = threading.Thread(
                target=self._run_loop, name="RGBWriterThread", daemon=True
            )
            self._thread.start()
        self._logger.info("Started lighting engine: mode='%s' at %.1f Hz", mode_name, hz)

    def stop(self, restore: bool = True) -> None:
        """Stop hardware communication immediately and optionally restore baseline."""
        self._stop_event.set()
        thread = None
        with self._lock:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        with self._lock:
            self._thread = None
            prev_state = self._state
            halted = prev_state == "HALTED"
            was_idle = prev_state == "IDLE"
            restore_rgb = self._restore_rgb
            if not halted:
                self._state = "STOPPED"

        if restore and not halted and not was_idle and restore_rgb is not None:
            try:
                res = self.bridge.set_color(restore_rgb)
                with self._lock:
                    self._last_rc = res.return_code
                    self._last_frame = FrameState(
                        rgb=restore_rgb,
                        hue_deg=0.0,
                        brightness=1.0,
                        breath_wave=1.0,
                        elapsed_s=self._last_frame.elapsed_s,
                        mode=self._params.mode,
                    )
                self._logger.info(
                    "Stopped and restored %s (rc=0x%02X, %.2f ms)",
                    restore_rgb.to_hex(),
                    res.return_code,
                    res.latency_ms,
                )
            except Exception as exc:
                self._logger.error("Restore write failed on stop: %s", exc)
        elif halted:
            self._logger.info("Stopped after hardware halt (restore skipped).")
        else:
            self._logger.info("Stopped lighting engine.")

    # ------------------------------------------------------------- main loop --
    def _run_loop(self) -> None:
        last_tick = time.perf_counter()
        last_probe = 0.0  # Force immediate probe on startup
        last_sent: RGB | None = None
        next_wake = last_tick
        is_idle = False

        while not self._stop_event.is_set():
            now = time.perf_counter()

            # Check backlight ON/OFF state at low frequency (default 0.5 s / ~0.01% CPU).
            if is_idle or (now - last_probe >= self._idle_poll_s):
                last_probe = now
                backlight_off = self._is_backlight_off()
                if backlight_off and not is_idle:
                    is_idle = True
                    last_sent = None
                    with self._lock:
                        self._state = "IDLE"
                        self._idle_transitions += 1
                    self._logger.info(
                        "Backlight OFF detected — entering IDLE mode (no animation math or HW writes)."
                    )
                elif (not backlight_off) and is_idle:
                    is_idle = False
                    last_sent = None
                    last_tick = time.perf_counter()
                    next_wake = last_tick
                    with self._lock:
                        self._state = "RUNNING"
                    self._logger.info("Backlight ON detected — resuming lighting from IDLE.")

            if is_idle:
                # Ultra-low-power standby: zero animation calculation, zero SetDCHU_Data calls.
                if self._stop_event.wait(self._idle_poll_s):
                    break
                continue

            dt = now - last_tick
            last_tick = now

            with self._lock:
                params = self._params
                interval = 1.0 / self._update_hz

            frame = self._engine.advance(dt, params)

            if frame.rgb == last_sent:
                with self._lock:
                    self._last_frame = frame
                    self._skipped_duplicates += 1
            else:
                try:
                    res = self.bridge.set_color(frame.rgb)
                    last_sent = frame.rgb
                    with self._lock:
                        self._last_frame = frame
                        self._writes += 1
                        self._consecutive_failures = 0
                        self._latency_sum_ms += res.latency_ms
                        self._last_rc = res.return_code
                except (DCHUError, OSError, Exception) as exc:
                    with self._lock:
                        self._last_frame = frame
                        self._failures += 1
                        self._consecutive_failures += 1
                        consec = self._consecutive_failures
                        self._last_error = str(exc)
                        if consec >= MAX_CONSECUTIVE_FAILURES:
                            self._state = "HALTED"
                    self._logger.error(
                        "Hardware write failed (%d/%d): %s",
                        consec,
                        MAX_CONSECUTIVE_FAILURES,
                        exc,
                    )
                    if consec >= MAX_CONSECUTIVE_FAILURES:
                        self._logger.error(
                            "Halting hardware writer after %d consecutive failures.",
                            MAX_CONSECUTIVE_FAILURES,
                        )
                        self._stop_event.set()
                        break

            # Drift-free sleep until next scheduled slot (zero CPU spin).
            next_wake += interval
            sleep_s = next_wake - time.perf_counter()
            if sleep_s > 0.0:
                if self._stop_event.wait(sleep_s):
                    break
            else:
                # Fell behind (e.g. slow ACPI call); resync instead of bursting.
                next_wake = time.perf_counter()

        with self._lock:
            if self._state in ("RUNNING", "IDLE"):
                self._state = "STOPPED"
