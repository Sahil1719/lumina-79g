"""Step 4a visual verification test for Acer Aspire 7 A715-79G.

Sequence (user-observed):
  1. Verify WHQL DriverStore InsydeDCHU.dll SHA-256 (Build A).
  2. Read and record original AppSettings (0x20 and 0x50..0x53).
  3. Set RED   (#FF0000) and hold for 5 seconds.
  4. Set GREEN (#00FF00) and hold for 5 seconds.
  5. Set BLUE  (#0000FF) and hold for 5 seconds.
  6. Set WHITE (#FFFFFF) and hold for 5 seconds.
  7. Attempt to restore the original colour via SetDCHU_Data(0x67).
  8. Re-read AppSettings (0x20 and 0x50..0x53) and save full JSON log.

Safety constraints:
- Uses ONLY ReadAppSettings and SetDCHU_Data(0x67, ...).
- Uses POINTER(c_uint8) binary buffers (NOT c_char_p).
- NEVER binds or calls WriteAppSettings, SetDCHU_DataEx, or experimental modes.
- Stops immediately on any unexpected return code (expects 0x67) or exception.
- Supports Ctrl+C to abort cleanly at any point.
"""

from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import time

DLL_PATH = Path(
    r"C:\Windows\System32\DriverStore\FileRepository"
    r"\acpibridge1.inf_amd64_6172acb3e289f51f\InsydeDCHU.dll"
)
EXPECTED_SHA256 = "430D522C811A5DF1037D07714C47316967C015391985E3F9A0915EEFC46D328F"

DCHU_CMD_RGB = 0x67
ZONE_LEFT_SINGLE = 0xF0
EXPECTED_SET_RC = 0x67  # Verified on this unit in Step 4a run #1

SEQUENCE = [
    ("RED", (255, 0, 0)),
    ("GREEN", (0, 255, 0)),
    ("BLUE", (0, 0, 255)),
    ("WHITE", (255, 255, 255)),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def fmt_hex(data: bytes | list[int]) -> str:
    return "[" + ", ".join(f"0x{b:02X}" for b in data) + "]"


def build_payload(r: int, g: int, b: int, zone: int = ZONE_LEFT_SINGLE) -> tuple[int, bytes]:
    b8r8g8 = ((b & 0xFF) << 16) | ((r & 0xFF) << 8) | (g & 0xFF)
    code = ((zone & 0xFF) << 24) | b8r8g8
    return code, struct.pack("<I", code)  # [G, R, B, Zone]


def list_vendor_processes() -> list[dict]:
    script = (
        "$p = Get-Process -Name FnKey,DCHUService,HKClipSvc -ErrorAction SilentlyContinue | "
        "Select-Object ProcessName,Id; @($p) | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        data = json.loads(proc.stdout)
        return data if isinstance(data, list) else [data]
    return []


def parse_rgb(val: str) -> tuple[int, int, int]:
    parts = [p.strip() for p in val.split(",")]
    if len(parts) != 3:
        raise argparse.ArgumentTypeError("Expected R,G,B (e.g. 127,0,200)")
    rgb = tuple(int(p) for p in parts)
    if any(not (0 <= c <= 255) for c in rgb):
        raise argparse.ArgumentTypeError("Each RGB channel must be 0..255")
    return rgb  # type: ignore[return-value]


def interpret_restore_candidate(bytes_0x50_0x53: list[int]) -> tuple[int, int, int]:
    """Best-effort mapping assuming 0x51=G, 0x52=R, 0x53=B (unverified assumption)."""
    if len(bytes_0x50_0x53) >= 4:
        return (bytes_0x50_0x53[2], bytes_0x50_0x53[1], bytes_0x50_0x53[3])
    return (127, 0, 200)


class MinimalDCHU:
    """Strictly binds only ReadAppSettings and SetDCHU_Data (never WriteAppSettings)."""

    def __init__(self, dll_path: Path):
        if struct.calcsize("P") * 8 != 64:
            raise RuntimeError("64-bit Python is required for x64 InsydeDCHU.dll")
        if not dll_path.exists():
            raise FileNotFoundError(f"DLL not found: {dll_path}")
        digest = sha256_file(dll_path)
        if digest != EXPECTED_SHA256:
            raise RuntimeError(f"SHA-256 mismatch: expected {EXPECTED_SHA256}, got {digest}")
        self.sha256 = digest
        self.dll = ctypes.WinDLL(str(dll_path), use_last_error=True)

        self._read = self.dll.ReadAppSettings
        self._read.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint8),
        ]
        self._read.restype = ctypes.c_uint32

        self._set = self.dll.SetDCHU_Data
        self._set.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_uint32,
        ]
        self._set.restype = ctypes.c_uint32

    def read_app_settings(self, page: int, offset: int, length: int) -> dict:
        buf = (ctypes.c_uint8 * length)()
        ctypes.set_last_error(0)
        t0 = time.perf_counter()
        rc = int(self._read(page, offset, length, buf))
        err = int(ctypes.get_last_error())
        ms = round((time.perf_counter() - t0) * 1000.0, 3)
        raw = list(buf)
        return {
            "op": "ReadAppSettings",
            "page": page,
            "offset": f"0x{offset:02X}",
            "length": length,
            "return_code": rc,
            "return_code_hex": f"0x{rc:08X}",
            "win32_last_error": err,
            "latency_ms": ms,
            "bytes": raw,
            "bytes_hex": fmt_hex(raw),
        }

    def set_rgb(self, r: int, g: int, b: int, zone: int = ZONE_LEFT_SINGLE) -> dict:
        code, payload = build_payload(r, g, b, zone)
        buf = (ctypes.c_uint8 * len(payload))(*payload)
        ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))
        ctypes.set_last_error(0)
        t0 = time.perf_counter()
        rc = int(self._set(DCHU_CMD_RGB, ptr, len(payload)))
        err = int(ctypes.get_last_error())
        ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "op": "SetDCHU_Data",
            "command": f"0x{DCHU_CMD_RGB:02X}",
            "length": len(payload),
            "rgb": [r, g, b],
            "hex": f"#{r:02X}{g:02X}{b:02X}",
            "code_u32": f"0x{code:08X}",
            "bytes": list(payload),
            "bytes_hex": fmt_hex(payload),
            "return_code": rc,
            "return_code_hex": f"0x{rc:08X}",
            "win32_last_error": err,
            "latency_ms": ms,
        }


def countdown(seconds: int, label: str) -> None:
    for remaining in range(seconds, 0, -1):
        print(f"    Holding {label}: {remaining}s remaining...", flush=True)
        time.sleep(1.0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Step 4a visual keyboard verification")
    parser.add_argument("--dry-run", action="store_true", help="Simulate prompts without touching hardware")
    parser.add_argument("--no-prompt", action="store_true", help="Skip Enter prompt and use a 3s countdown")
    parser.add_argument("--hold-seconds", type=int, default=5, help="Hold seconds per colour (default: 5)")
    parser.add_argument(
        "--restore-rgb",
        type=parse_rgb,
        default=None,
        help="Optional explicit R,G,B to restore instead of deriving from 0x50..0x53",
    )
    args = parser.parse_args()

    log_dir = Path(__file__).resolve().parent / "logs"
    record: dict = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "dry_run": args.dry_run,
        "dll_path": str(DLL_PATH),
        "expected_sha256": EXPECTED_SHA256,
        "write_app_settings_bound": False,
        "experimental_modes_used": False,
        "hold_seconds": args.hold_seconds,
        "processes_before": list_vendor_processes(),
        "reads_before": [],
        "writes": [],
        "restore": None,
        "reads_after": [],
        "aborted": False,
        "abort_reason": None,
    }

    print("=" * 72, flush=True)
    print(" Acer Aspire 7 A715-79G — Visual RGB Verification Test (Step 4a #2)", flush=True)
    print("=" * 72, flush=True)
    print(f"Mode: {'DRY-RUN (no hardware calls)' if args.dry_run else 'LIVE HARDWARE (SetDCHU_Data 0x67 only)'}", flush=True)
    print(f"DLL:  {DLL_PATH}", flush=True)
    print("Ctrl+C aborts immediately.\n", flush=True)

    dchu = None
    if not args.dry_run:
        dchu = MinimalDCHU(DLL_PATH)
        record["verified_sha256"] = dchu.sha256
        print(f"[OK] DLL SHA-256 verified: {dchu.sha256}", flush=True)
    else:
        digest = sha256_file(DLL_PATH)
        record["verified_sha256"] = digest
        print(f"[DRY-RUN] DLL SHA-256 verified (not loaded): {digest}", flush=True)

    print(f"Active vendor processes: {record['processes_before']}\n", flush=True)

    # 1. Read original settings
    print("[Step 1] Reading current lighting settings (ReadAppSettings)...", flush=True)
    bytes_0x50 = [0x00, 0x00, 0x7F, 0xC8]
    if dchu is not None:
        for page, offset, length, label in [
            (2, 0x20, 1, "mode_byte_0x20"),
            (2, 0x50, 4, "color_region_0x50_0x53"),
        ]:
            res = dchu.read_app_settings(page, offset, length)
            res["label"] = label
            record["reads_before"].append(res)
            if label == "color_region_0x50_0x53":
                bytes_0x50 = res["bytes"]
            print(
                f"  {label}: bytes={res['bytes_hex']}  "
                f"rc={res['return_code']} ({res['return_code_hex']})  "
                f"err={res['win32_last_error']}  latency={res['latency_ms']} ms",
                flush=True,
            )
    else:
        print("  [DRY-RUN] Skipped ReadAppSettings.", flush=True)

    restore_rgb = args.restore_rgb if args.restore_rgb is not None else interpret_restore_candidate(bytes_0x50)
    restore_source = "explicit --restore-rgb" if args.restore_rgb is not None else f"best-effort from 0x50..0x53 {fmt_hex(bytes_0x50)} assuming [?, G, R, B]"
    print(f"\nPlanned restore colour: RGB{restore_rgb} (#{restore_rgb[0]:02X}{restore_rgb[1]:02X}{restore_rgb[2]:02X}) [{restore_source}]", flush=True)
    print("Sequence: RED (5s) -> GREEN (5s) -> BLUE (5s) -> WHITE (5s) -> RESTORE\n", flush=True)

    if not args.dry_run:
        if not args.no_prompt and sys.stdin.isatty():
            input("Look at your keyboard, then press ENTER to begin... ")
        else:
            print("Starting in 3 seconds — watch your keyboard now!", flush=True)
            countdown(3, "pre-start")
    print("", flush=True)

    # 2. Visual colour sequence
    wrote_any = False
    try:
        for idx, (name, (r, g, b)) in enumerate(SEQUENCE, start=1):
            code, payload = build_payload(r, g, b)
            print(
                f">>> [{idx}/4] CHANGING KEYBOARD TO {name} (#{r:02X}{g:02X}{b:02X}) "
                f"— observe for {args.hold_seconds} seconds <<<",
                flush=True,
            )
            if dchu is not None:
                res = dchu.set_rgb(r, g, b)
                res["color_name"] = name
                record["writes"].append(res)
                print(
                    f"    SetDCHU_Data(0x67, {res['bytes_hex']}, 4) -> "
                    f"rc={res['return_code']} ({res['return_code_hex']}), "
                    f"err={res['win32_last_error']}, latency={res['latency_ms']} ms",
                    flush=True,
                )
                if res["return_code"] != EXPECTED_SET_RC or res["win32_last_error"] != 0:
                    record["aborted"] = True
                    record["abort_reason"] = (
                        f"Unexpected result on {name}: rc={res['return_code_hex']}, "
                        f"win32_last_error={res['win32_last_error']}"
                    )
                    print(f"\n[ABORT] {record['abort_reason']}", flush=True)
                    break
                wrote_any = True
                countdown(args.hold_seconds, name)
            else:
                print(
                    f"    [DRY-RUN] Would call SetDCHU_Data(0x67, {fmt_hex(payload)}, 4) code=0x{code:08X}",
                    flush=True,
                )
            print("", flush=True)
    except KeyboardInterrupt:
        record["aborted"] = True
        record["abort_reason"] = "User pressed Ctrl+C"
        print("\n[ABORT] Interrupted by user (Ctrl+C).", flush=True)
    except BaseException as exc:
        record["aborted"] = True
        record["abort_reason"] = f"{type(exc).__name__}: {exc}"
        print(f"\n[ABORT] {record['abort_reason']}", flush=True)
    finally:
        # 3. Restore original colour
        rr, rg, rb = restore_rgb
        print(f">>> [Restore] Attempting to restore RGB({rr}, {rg}, {rb}) (#{rr:02X}{rg:02X}{rb:02X}) <<<", flush=True)
        if dchu is not None and wrote_any and (not record["aborted"] or record["abort_reason"] == "User pressed Ctrl+C"):
            try:
                res = dchu.set_rgb(rr, rg, rb)
                res["color_name"] = "RESTORE"
                res["source"] = restore_source
                record["restore"] = res
                print(
                    f"    SetDCHU_Data(0x67, {res['bytes_hex']}, 4) -> "
                    f"rc={res['return_code']} ({res['return_code_hex']}), "
                    f"err={res['win32_last_error']}, latency={res['latency_ms']} ms",
                    flush=True,
                )
            except Exception as exc:
                record["restore"] = {"error": f"{type(exc).__name__}: {exc}"}
                print(f"    [ERROR] Restore failed: {exc}", flush=True)
        elif args.dry_run:
            code, payload = build_payload(rr, rg, rb)
            record["restore"] = {"dry_run": True, "payload": fmt_hex(payload)}
            print(f"    [DRY-RUN] Would call SetDCHU_Data(0x67, {fmt_hex(payload)}, 4) code=0x{code:08X}", flush=True)
        else:
            record["restore"] = {"skipped": True, "reason": record["abort_reason"] or "Nothing written"}
            print("    Skipped restore write.", flush=True)

        # 4. Re-read AppSettings
        if dchu is not None:
            print("\n[Post-check] Reading settings after test (ReadAppSettings)...", flush=True)
            for page, offset, length, label in [
                (2, 0x20, 1, "mode_byte_0x20"),
                (2, 0x50, 4, "color_region_0x50_0x53"),
            ]:
                try:
                    res = dchu.read_app_settings(page, offset, length)
                    res["label"] = label
                    record["reads_after"].append(res)
                    print(
                        f"  {label}: bytes={res['bytes_hex']}  "
                        f"rc={res['return_code']} ({res['return_code_hex']})  "
                        f"err={res['win32_last_error']}  latency={res['latency_ms']} ms",
                        flush=True,
                    )
                except Exception as exc:
                    record["reads_after"].append({"label": label, "error": str(exc)})
                    print(f"  {label}: ERROR {exc}", flush=True)

        record["processes_after"] = list_vendor_processes()
        print(f"Active vendor processes after: {record['processes_after']}", flush=True)

        log_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        tag = "dry_run" if args.dry_run else "visual"
        log_path = log_dir / f"step4a_{tag}_{ts}.json"
        log_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        print(f"\nSaved log: {log_path}", flush=True)

    return 1 if record["aborted"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
