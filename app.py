"""Entry point for the Acer Aspire 7 A715-79G RGB Breathing Rainbow Controller.

Usage:
  python app.py                     # Launch Tkinter GUI (real hardware, default Rainbow Breathing)
  python app.py --dry-run           # Launch Tkinter GUI in offline simulation mode
  python app.py --smoke-test 8      # Run 8 s conservative Rainbow Breathing hardware test & restore
  python app.py --dry-run --smoke-test 4
"""

from __future__ import annotations

import argparse
import ctypes
import sys
import time

from dchu_bridge import DryRunBridge, InsydeDCHUBridge
from effects import EffectParams, Mode
from gui import launch_gui
from scheduler import DEFAULT_UPDATE_HZ, RGBScheduler
from tray import signal_existing_tray_window

SINGLE_INSTANCE_MUTEX = "Local\\AcerA715RGB_Controller_SingleInstance"
ERROR_ALREADY_EXISTS = 183
WINDOW_TITLE = "Acer Aspire 7 A715-79G — RGB Controller"


def acquire_single_instance_mutex(name: str = SINGLE_INSTANCE_MUTEX) -> int | None:
    """Return mutex handle if first instance, or None if another GUI is already open."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, name)
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        if handle:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
        return None
    return int(handle) if handle else None


def focus_existing_window(title: str = WINDOW_TITLE) -> None:
    if signal_existing_tray_window():
        return
    user32 = ctypes.WinDLL("user32")
    hwnd = user32.FindWindowW(None, title)
    if hwnd:
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)


def run_smoke_test(
    duration_s: float,
    dry_run: bool,
    breath_period_s: float = 4.0,
    color_period_s: float = 12.0,
    update_hz: float = DEFAULT_UPDATE_HZ,
) -> int:
    bridge = DryRunBridge() if dry_run else InsydeDCHUBridge()
    params = EffectParams(
        mode=Mode.RAINBOW_BREATHING,
        breath_period_s=breath_period_s,
        color_period_s=color_period_s,
        min_brightness=0.03,
        max_brightness=1.0,
        luminance_balance=True,
    )
    sched = RGBScheduler(bridge, initial_params=params, update_hz=update_hz)
    base = sched.capture_baseline()
    print(f"Bridge: {bridge.dll_path} (dry_run={bridge.is_dry_run})")
    if base:
        print(
            f"Baseline: mode=0x{base.mode_byte:02X}, "
            f"0x50..0x53={[f'0x{b:02X}' for b in base.raw_0x50_0x53]}, "
            f"restore_candidate={base.restore_candidate.to_hex() if base.restore_candidate else None}"
        )

    print(
        f"Running Rainbow Breathing smoke test for {duration_s:.1f}s "
        f"(breath={breath_period_s:.1f}s, rainbow={color_period_s:.1f}s, rate={update_hz:.0f} Hz)...",
        flush=True,
    )
    sched.start()
    try:
        t_end = time.perf_counter() + duration_s
        while time.perf_counter() < t_end:
            snap = sched.snapshot()
            print(
                f"  t={snap.elapsed_s:4.1f}s | {snap.current_rgb.to_hex()} | "
                f"hue={snap.hue_deg:5.1f}° | brt={snap.brightness*100:5.1f}% | "
                f"writes={snap.writes:3d} skipped={snap.skipped_duplicates:2d} "
                f"fails={snap.failures} avg={snap.avg_latency_ms:.2f}ms",
                flush=True,
            )
            if snap.state == "HALTED":
                print(f"HALTED: {snap.last_error}", flush=True)
                break
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("Interrupted by user.", flush=True)
    finally:
        sched.stop(restore=True)

    snap = sched.snapshot()
    print(
        f"Final: state={snap.state}, writes={snap.writes}, "
        f"skipped={snap.skipped_duplicates}, failures={snap.failures}, "
        f"avg_latency={snap.avg_latency_ms:.2f}ms, last_rc="
        f"{f'0x{snap.last_rc:02X}' if snap.last_rc is not None else 'None'}"
    )
    return 0 if snap.state != "HALTED" else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Acer Aspire 7 A715-79G RGB Breathing Rainbow Controller"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run without touching hardware (offline preview / test)",
    )
    parser.add_argument(
        "--auto-start",
        action="store_true",
        help="Automatically press Start when the GUI opens",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="Start hidden in the Windows taskbar system tray (hidden icons)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="Wait N seconds after launch before connecting to DCHU (useful at boot)",
    )
    parser.add_argument(
        "--smoke-test",
        type=float,
        default=None,
        metavar="SECONDS",
        help="Run a headless Rainbow Breathing test for N seconds and restore",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=DEFAULT_UPDATE_HZ,
        help="Update rate in Hz (5..25, default 20)",
    )
    args = parser.parse_args()

    if args.smoke_test is not None:
        return run_smoke_test(
            duration_s=max(1.0, args.smoke_test),
            dry_run=args.dry_run,
            update_hz=args.rate,
        )

    mutex_handle = None
    if not args.dry_run:
        mutex_handle = acquire_single_instance_mutex()
        if mutex_handle is None:
            focus_existing_window()
            return 0
    try:
        if args.delay > 0.0:
            time.sleep(min(float(args.delay), 120.0))
        return launch_gui(
            dry_run=args.dry_run,
            auto_start=args.auto_start,
            start_hidden=args.tray,
        )
    finally:
        if mutex_handle is not None:
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.CloseHandle(ctypes.c_void_p(mutex_handle))


if __name__ == "__main__":
    raise SystemExit(main())
