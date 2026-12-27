"""Automated unit & integration tests (Stages 1, 2, 3, and GUI lifecycle).

Runs completely offline using DryRunBridge — never touches keyboard hardware.
"""

from __future__ import annotations

from pathlib import Path
import sys
import time
import tkinter as tk
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from color_math import (
    RGB,
    apply_luminance_balance,
    breathing_brightness,
    breathing_wave,
    hsv_to_rgb_balanced,
    lerp_rgb,
)
from dchu_bridge import DryRunBridge, IdleRule, build_rgb_packet
from effects import AnimationEngine, EffectParams, Mode
from gui import RGBControllerApp
from scheduler import MAX_CONSECUTIVE_FAILURES, RGBScheduler
from tray import NOTIFYICONDATAW, SystemTray
import ctypes


class TestStage1ColorMath(unittest.TestCase):
    def test_rgb_hex_roundtrip(self) -> None:
        self.assertEqual(RGB.from_hex("#ff00aa"), RGB(255, 0, 170))
        self.assertEqual(RGB.from_hex("0f8"), RGB(0, 255, 136))
        self.assertEqual(RGB.from_hex("0x123456"), RGB(0x12, 0x34, 0x56))
        self.assertEqual(RGB(10, 20, 30).to_hex(), "#0A141E")
        with self.assertRaises(ValueError):
            RGB.from_hex("not-a-hex")
        with self.assertRaises(ValueError):
            RGB(256, 0, 0)

    def test_breathing_wave_endpoints_and_symmetry(self) -> None:
        self.assertAlmostEqual(breathing_wave(0.0), 0.0, places=6)
        self.assertAlmostEqual(breathing_wave(0.25), 0.5, places=6)
        self.assertAlmostEqual(breathing_wave(0.5), 1.0, places=6)
        self.assertAlmostEqual(breathing_wave(0.75), 0.5, places=6)
        self.assertAlmostEqual(breathing_wave(1.0), 0.0, places=6)

    def test_breathing_floor_and_ceiling(self) -> None:
        self.assertAlmostEqual(breathing_brightness(0.0, 0.05, 0.8), 0.05, places=6)
        self.assertAlmostEqual(breathing_brightness(0.5, 0.05, 0.8), 0.80, places=6)
        # If min > max, clamps safely
        self.assertAlmostEqual(breathing_brightness(0.5, 0.9, 0.4), 0.4, places=6)

    def test_luminance_balance_preserves_hue_ratio(self) -> None:
        # Pure yellow (1, 1, 0) has luminance 0.9278 > 0.75, must scale equally
        r, g, b = apply_luminance_balance(1.0, 1.0, 0.0, cap=0.75)
        self.assertAlmostEqual(r, g, places=6)
        self.assertEqual(b, 0.0)
        self.assertAlmostEqual(0.2126 * r + 0.7152 * g, 0.75, places=5)

    def test_hsv_rainbow_primaries(self) -> None:
        red = hsv_to_rgb_balanced(0.0, 1.0, 1.0, luminance_balance=False)
        green = hsv_to_rgb_balanced(1 / 3, 1.0, 1.0, luminance_balance=False)
        blue = hsv_to_rgb_balanced(2 / 3, 1.0, 1.0, luminance_balance=False)
        self.assertEqual(red, RGB(255, 0, 0))
        self.assertEqual(green, RGB(0, 255, 0))
        self.assertEqual(blue, RGB(0, 0, 255))

    def test_dchu_packet_layout(self) -> None:
        # Little-endian [G, R, B, Zone]
        code, buf = build_rgb_packet(RGB(0x11, 0x22, 0x33), zone=0xF0)
        self.assertEqual(code, 0xF0331122)
        self.assertEqual(buf, bytes([0x22, 0x11, 0x33, 0xF0]))

    def test_lerp_rgb(self) -> None:
        self.assertEqual(lerp_rgb(RGB(0, 0, 0), RGB(200, 100, 50), 0.5), RGB(100, 50, 25))


class TestStage2AnimationEngine(unittest.TestCase):
    def test_rainbow_breathing_smoothness_no_jumps(self) -> None:
        eng = AnimationEngine()
        params = EffectParams(
            mode=Mode.RAINBOW_BREATHING,
            breath_period_s=4.0,
            color_period_s=24.0,
            min_brightness=0.03,
            max_brightness=1.0,
        )
        dt = 0.05  # 20 Hz
        frames = [eng.advance(dt, params) for _ in range(480)]  # Full 24 s loop

        # Verify smooth frame-to-frame channel delta (no abrupt jumps anywhere)
        max_delta = 0
        for a, b in zip(frames, frames[1:]):
            d = max(abs(a.rgb.r - b.rgb.r), abs(a.rgb.g - b.rgb.g), abs(a.rgb.b - b.rgb.b))
            max_delta = max(max_delta, d)
        self.assertLessEqual(max_delta, 15, f"Unexpected colour jump: delta={max_delta}")

        # Verify full breathing range exercised (near floor and near peak)
        brts = [f.brightness for f in frames]
        self.assertLess(min(brts), 0.05)
        self.assertGreater(max(brts), 0.99)

        # Verify hue spans full spectrum
        hues = [f.hue_deg for f in frames]
        self.assertLess(min(hues), 5.0)
        self.assertGreater(max(hues), 350.0)

    def test_live_speed_change_causes_no_phase_jump(self) -> None:
        eng = AnimationEngine()
        p_fast = EffectParams(mode=Mode.RAINBOW_BREATHING, breath_period_s=2.0, color_period_s=10.0)
        p_slow = EffectParams(mode=Mode.RAINBOW_BREATHING, breath_period_s=10.0, color_period_s=40.0)

        for _ in range(20):
            f_before = eng.advance(0.05, p_fast)
        f_after = eng.advance(0.05, p_slow)

        self.assertLess(abs(f_after.brightness - f_before.brightness), 0.05)
        self.assertLess(abs(f_after.hue_deg - f_before.hue_deg), 5.0)

    def test_all_modes_run_cleanly(self) -> None:
        for mode in Mode:
            eng = AnimationEngine()
            params = EffectParams(mode=mode, base_color=RGB(10, 120, 240))
            f = eng.advance(0.05, params)
            self.assertIsInstance(f.rgb, RGB)
            self.assertEqual(f.mode, mode)

        # Static scales cleanly by max_brightness
        eng = AnimationEngine()
        f = eng.advance(0.05, EffectParams(mode=Mode.STATIC, base_color=RGB(200, 100, 50), max_brightness=0.5))
        self.assertEqual(f.rgb, RGB(100, 50, 25))


class TestStage3Scheduler(unittest.TestCase):
    def test_duplicate_suppression_in_static_mode(self) -> None:
        bridge = DryRunBridge()
        sched = RGBScheduler(
            bridge,
            initial_params=EffectParams(mode=Mode.STATIC, base_color=RGB(255, 0, 0)),
            update_hz=20.0,
        )
        sched.start()
        time.sleep(0.35)
        sched.stop(restore=False)

        snap = sched.snapshot()
        self.assertEqual(snap.writes, 1)
        self.assertGreater(snap.skipped_duplicates, 2)
        self.assertEqual(snap.failures, 0)

    def test_halts_after_three_consecutive_failures(self) -> None:
        bridge = DryRunBridge(fail_next=10)
        sched = RGBScheduler(
            bridge,
            initial_params=EffectParams(mode=Mode.SMOOTH_RAINBOW, color_period_s=2.0),
            update_hz=20.0,
        )
        sched.start()
        time.sleep(0.4)
        snap = sched.snapshot()
        sched.stop(restore=True)

        self.assertEqual(snap.state, "HALTED")
        self.assertEqual(snap.failures, MAX_CONSECUTIVE_FAILURES)
        self.assertIsNotNone(snap.last_error)
        # Restore must NOT write after HALTED
        self.assertEqual(len(bridge.history), 0)

    def test_restore_runs_on_clean_stop(self) -> None:
        bridge = DryRunBridge()
        sched = RGBScheduler(
            bridge,
            initial_params=EffectParams(mode=Mode.RAINBOW_BREATHING),
            update_hz=20.0,
        )
        sched.capture_baseline()
        sched.start()
        time.sleep(0.15)
        sched.stop(restore=True)

        self.assertEqual(bridge.history[-1][0], RGB(127, 0, 200))

    def test_auto_idle_pauses_writes_and_resumes_cleanly(self) -> None:
        bridge = DryRunBridge()
        rule = IdleRule(page=2, offset=0x24, off_values=(0,))
        sched = RGBScheduler(
            bridge,
            initial_params=EffectParams(mode=Mode.SMOOTH_RAINBOW, color_period_s=4.0),
            update_hz=20.0,
            idle_rule=rule,
            auto_idle=True,
            idle_poll_s=0.15,
        )
        sched.start()
        time.sleep(0.25)
        self.assertEqual(sched.snapshot().state, "RUNNING")
        writes_before_idle = sched.snapshot().writes
        self.assertGreater(writes_before_idle, 0)

        # Simulate Fn+* turning backlight OFF -> state must enter IDLE and STOP writing
        bridge.set_simulated_byte(2, 0x24, 0)
        time.sleep(0.30)
        snap_idle = sched.snapshot()
        self.assertEqual(snap_idle.state, "IDLE")
        self.assertGreaterEqual(snap_idle.idle_transitions, 1)
        writes_at_idle = snap_idle.writes

        time.sleep(0.30)
        self.assertEqual(sched.snapshot().writes, writes_at_idle, "IDLE mode must make zero writes")

        # Simulate Fn+* turning backlight ON -> state must resume RUNNING & write again
        bridge.set_simulated_byte(2, 0x24, 1)
        time.sleep(0.35)
        snap_resumed = sched.snapshot()
        self.assertEqual(snap_resumed.state, "RUNNING")
        self.assertGreater(snap_resumed.writes, writes_at_idle)

        # Stopping while IDLE must NOT emit a restore write that turns LEDs back on
        bridge.set_simulated_byte(2, 0x24, 0)
        time.sleep(0.30)
        self.assertEqual(sched.snapshot().state, "IDLE")
        history_len = len(bridge.history)
        sched.stop(restore=True)
        self.assertEqual(sched.snapshot().state, "STOPPED")
        self.assertEqual(len(bridge.history), history_len)


class TestStage5GUILifecycle(unittest.TestCase):
    def test_gui_default_mode_controls_start_stop_exit(self) -> None:
        root = tk.Tk()
        root.withdraw()
        bridge = DryRunBridge()
        sched = RGBScheduler(bridge, update_hz=20.0)
        app = RGBControllerApp(
            root,
            sched,
            auto_start=False,
            config_path=None,
            enable_tray=False,
        )

        # Default mode must be Smooth Rainbow with screenshot settings
        self.assertEqual(app._mode_var.get(), Mode.SMOOTH_RAINBOW.value)
        self.assertAlmostEqual(app._breath_period_var.get(), 8.0)
        self.assertAlmostEqual(app._color_period_var.get(), 24.0)
        self.assertAlmostEqual(app._max_brt_var.get(), 73.0)
        self.assertAlmostEqual(app._min_brt_var.get(), 3.0)
        self.assertAlmostEqual(app._hz_var.get(), 20.0)
        self.assertTrue(app._lum_balance_var.get())
        self.assertTrue(app._restore_on_stop_var.get())

        # Start -> adjust sliders -> switch mode -> Stop -> Close
        app.on_start()
        root.update()
        self.assertTrue(sched.is_running())

        app._breath_period_var.set(6.0)
        app._color_period_var.set(18.0)
        app._max_brt_var.set(80.0)
        app._min_brt_var.set(5.0)
        app._on_param_change()
        params = sched.get_params()
        self.assertAlmostEqual(params.breath_period_s, 6.0)
        self.assertAlmostEqual(params.max_brightness, 0.80)
        self.assertAlmostEqual(params.min_brightness, 0.05)

        app._mode_var.set(Mode.STATIC.value)
        app._hex_var.set("#00FF88")
        app._on_apply_hex()
        self.assertEqual(sched.get_params().base_color, RGB(0, 255, 136))
        self.assertEqual(sched.get_params().mode, Mode.STATIC)

        time.sleep(0.2)
        app.on_stop()
        root.update()
        self.assertFalse(sched.is_running())

        app._on_close()


class TestSystemTray(unittest.TestCase):
    def test_notifyicondataw_x64_size(self) -> None:
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(NOTIFYICONDATAW), 976)

    def test_close_hides_to_tray_and_keeps_running(self) -> None:
        root = tk.Tk()
        root.withdraw()
        bridge = DryRunBridge()
        sched = RGBScheduler(bridge, update_hz=20.0)
        app = RGBControllerApp(
            root,
            sched,
            auto_start=True,
            config_path=None,
            enable_tray=True,
        )
        root.update()
        self.assertIsNotNone(app._tray, "SystemTray failed to register icon")
        self.assertTrue(sched.is_running())

        # Clicking close (×) must hide window AND keep animation running
        app._on_close()
        root.update()
        self.assertTrue(app._hidden)
        self.assertTrue(sched.is_running())

        # Re-open from tray restores polling and visibility
        app.show_from_tray()
        root.update()
        self.assertFalse(app._hidden)
        self.assertTrue(sched.is_running())

        # Explicit Exit stops scheduler, removes tray icon, and destroys root
        app.on_exit()
        self.assertFalse(sched.is_running())
        self.assertIsNone(app._tray)


if __name__ == "__main__":
    unittest.main()
