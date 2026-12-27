"""Read-only detector for the Fn+* keyboard backlight shortcut.

Watches BOTH:
  1. ReadAppSettings pages 0, 1, and 2 (0x00..0xFF) every 150 ms for byte changes.
  2. Windows low-level keyboard hook (WH_KEYBOARD_LL) for vkCode/scanCode/flags.

Safety: 100% read-only. Never calls SetDCHU_Data or WriteAppSettings.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dchu_bridge import DEFAULT_DLL_PATH, EXPECTED_SHA256, sha256_file

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_QUIT = 0x0012


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


LOG_PATH = Path(__file__).resolve().parent / "logs" / "fn_star_detect.log"


def emit(line: str) -> None:
    print(line, flush=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_appsettings_monitor(
    stop_event: threading.Event,
    dll_path: Path,
    events: list[tuple[int, int, int, int]],
) -> None:
    if sha256_file(dll_path) != EXPECTED_SHA256:
        emit("[ERROR] InsydeDCHU.dll SHA-256 mismatch!")
        return
    dll = ctypes.WinDLL(str(dll_path), use_last_error=True)
    read_fn = dll.ReadAppSettings
    read_fn.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint8),
    ]
    read_fn.restype = ctypes.c_uint32

    pages = (0, 1, 2)
    prev: dict[int, bytes] = {}
    buf = (ctypes.c_uint8 * 256)()
    for p in pages:
        read_fn(p, 0, 256, buf)
        prev[p] = bytes(buf)

    emit(
        "[AppSettings] Baseline captured. "
        f"page2[0x20..0x27]={[f'0x{b:02X}' for b in prev[2][0x20:0x28]]}, "
        f"page2[0x50..0x53]={[f'0x{b:02X}' for b in prev[2][0x50:0x54]]}"
    )
    while not stop_event.is_set():
        for p in pages:
            read_fn(p, 0, 256, buf)
            cur = bytes(buf)
            old = prev[p]
            if cur != old:
                diffs = []
                for i in range(256):
                    if cur[i] != old[i]:
                        diffs.append(f"0x{i:02X}: 0x{old[i]:02X} -> 0x{cur[i]:02X}")
                        events.append((p, i, old[i], cur[i]))
                emit(f"[AppSettings CHANGE] page={p}  " + ", ".join(diffs))
                prev[p] = cur
        stop_event.wait(0.10)


def infer_idle_rule(events: list[tuple[int, int, int, int]]) -> dict | None:
    """Detect a clean A -> B -> A toggle (e.g. ON -> OFF -> ON) from captured diffs."""
    by_addr: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for page, off, old_v, new_v in events:
        by_addr.setdefault((page, off), []).append((old_v, new_v))

    candidates: list[tuple[int, int, int]] = []
    for (page, off), seq in by_addr.items():
        if len(seq) >= 2 and seq[0][1] == seq[1][0] and seq[1][1] == seq[0][0]:
            off_val = seq[0][1]
            candidates.append((page, off, off_val))

    if not candidates:
        return None
    # Prefer page 2, offset 0x24 if multiple bytes toggled, otherwise prefer off_val == 0
    candidates.sort(key=lambda c: (0 if (c[0], c[1]) == (2, 0x24) else 1, 0 if c[2] == 0 else 1))
    page, off, off_val = candidates[0]
    return {"page": page, "offset": off, "off_values": [off_val]}


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Fn+* backlight signal detector")
    parser.add_argument(
        "--save",
        action="store_true",
        help="Save a clearly detected ON->OFF->ON toggle rule into config.json",
    )
    args = parser.parse_args()

    duration_s = 20.0
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("", encoding="utf-8")
    emit("=" * 68)
    emit(" Fn+* Backlight Shortcut Detector (READ-ONLY)")
    emit("=" * 68)
    emit(f"Monitoring for {duration_s:.0f} seconds (logging to {LOG_PATH}).")
    emit("Press  Fn + *  to turn backlight OFF, wait 2s,")
    emit("then   Fn + *  to turn backlight ON, wait 2s.")
    emit("(Also try Fn + / or Fn + - once if you like.)\n")

    stop_event = threading.Event()
    events: list[tuple[int, int, int, int]] = []
    t = threading.Thread(
        target=run_appsettings_monitor, args=(stop_event, DEFAULT_DLL_PATH, events), daemon=True
    )
    t.start()

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.CallNextHookEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.SetWindowsHookExW.argtypes = [
        ctypes.c_int,
        HOOKPROC,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]

    @HOOKPROC
    def kb_proc(nCode: int, wParam: int, lParam: int) -> int:
        if nCode >= 0 and wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
            kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            emit(
                f"[KEY] vk=0x{kb.vkCode:02X} ({kb.vkCode:3d})  "
                f"scan=0x{kb.scanCode:02X} ({kb.scanCode:3d})  flags=0x{kb.flags:02X}"
            )
        return int(user32.CallNextHookEx(None, nCode, wParam, lParam))

    hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_proc, None, 0)
    if not hook:
        print(f"[WARN] Could not install WH_KEYBOARD_LL (err={ctypes.get_last_error()})", flush=True)

    kernel32 = ctypes.WinDLL("kernel32")
    main_tid = kernel32.GetCurrentThreadId()

    def stopper() -> None:
        stop_event.wait(duration_s)
        stop_event.set()
        user32.PostThreadMessageW(main_tid, WM_QUIT, 0, 0)

    threading.Thread(target=stopper, daemon=True).start()

    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        if hook:
            user32.UnhookWindowsHookEx(hook)
        t.join(timeout=1.0)
        rule = infer_idle_rule(events)
        if rule is not None:
            emit(
                f"\n[DETECTED] Toggle rule candidate: page={rule['page']}, "
                f"offset=0x{rule['offset']:02X}, off_values={rule['off_values']}"
            )
            if args.save:
                cfg = {}
                if CONFIG_PATH.exists():
                    try:
                        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                    except Exception:
                        cfg = {}
                cfg["idle_rule"] = rule
                cfg["auto_idle"] = True
                CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
                emit(f"[SAVED] Wrote idle_rule into {CONFIG_PATH}. Restart the RGB tray app to activate!")
        else:
            emit("\n[INFO] No clean ON->OFF->ON byte toggle detected in AppSettings.")
        emit("\nDone monitoring.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
