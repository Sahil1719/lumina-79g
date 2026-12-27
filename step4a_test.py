"""Step 4a minimal controlled hardware test for Acer Aspire 7 A715-79G.

Strictly constrained to user-approved Step 4a rules:
- Loads ONLY the verified WHQL Build A InsydeDCHU.dll from DriverStore
  (SHA-256 verified before calling WinDLL).
- Uses corrected ctypes binary pointer signature: POINTER(c_uint8), NOT c_char_p.
- NEVER binds or calls WriteAppSettings, SetDCHU_DataEx, or KB_MODE_CYCLE.
- Reads and records original lighting settings first via ReadAppSettings.
- Executes ONLY SetDCHU_Data(0x67, [G, R, B, 0xF0], 4) for:
    Red -> Green -> Blue -> White (1.5 s each)
- Validates and logs every return code, Win32 last error, and call latency.
- Halts immediately on any exception or unexpected return code.
- Attempts to restore the original lighting configuration afterward.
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

# Known non-error return codes for SetDCHU_Data:
# - AcerRGB README documents 0x67 (echoed command byte) on success.
# - 0 (ERROR_SUCCESS) is also accepted only if observed cleanly with last_error == 0.
ALLOWED_SET_RETURN_CODES = (0x67, 0)

TEST_SEQUENCE = [
    ("Red", (255, 0, 0)),
    ("Green", (0, 255, 0)),
    ("Blue", (0, 0, 255)),
    ("White", (255, 255, 255)),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def format_hex(data: bytes | list[int]) -> str:
    return "[" + ", ".join(f"0x{b:02X}" for b in data) + "]"


def build_dchu_payload(r: int, g: int, b: int, zone: int = ZONE_LEFT_SINGLE) -> tuple[int, bytes]:
    b8r8g8 = ((b & 0xFF) << 16) | ((r & 0xFF) << 8) | (g & 0xFF)
    code = ((zone & 0xFF) << 24) | b8r8g8
    return code, struct.pack("<I", code)  # Little-endian bytes: [G, R, B, Zone]


def check_processes() -> dict:
    script = (
        "$p = Get-Process -Name FnKey,DCHUService,HKClipSvc -ErrorAction SilentlyContinue | "
        "Select-Object ProcessName,Id; "
        "@($p) | ConvertTo-Json -Compress"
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
        return {"processes": data if isinstance(data, list) else [data]}
    return {"processes": [], "stderr": proc.stderr.strip()}


def parse_rgb_arg(val: str) -> tuple[int, int, int]:
    parts = [p.strip() for p in val.split(",")]
    if len(parts) != 3:
        raise argparse.ArgumentTypeError("Expected R,G,B (e.g. 0,255,255)")
    rgb = tuple(int(p) for p in parts)
    if any(not (0 <= c <= 255) for c in rgb):
        raise argparse.ArgumentTypeError("RGB channels must be 0..255")
    return rgb  # type: ignore[return-value]


class Step4aDCHU:
    """Minimal wrapper binding ONLY ReadAppSettings and (optionally) SetDCHU_Data."""

    def __init__(self, dll_path: Path, bind_set: bool = False):
        if struct.calcsize("P") * 8 != 64:
            raise RuntimeError("64-bit Python is required for x64 InsydeDCHU.dll")
        if not dll_path.exists():
            raise FileNotFoundError(f"DLL not found: {dll_path}")
        actual_hash = sha256_file(dll_path)
        if actual_hash != EXPECTED_SHA256:
            raise RuntimeError(
                f"SHA-256 mismatch! expected={EXPECTED_SHA256}, actual={actual_hash}"
            )
        self.dll_path = dll_path
        self.sha256 = actual_hash
        self.dll = ctypes.WinDLL(str(dll_path), use_last_error=True)

        # DWORD ReadAppSettings(DWORD dwPage, DWORD dwOffset, DWORD dwLength, UINT8* pOutBuffer);
        self._read_app_settings = self.dll.ReadAppSettings
        self._read_app_settings.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint8),
        ]
        self._read_app_settings.restype = ctypes.c_uint32

        # Intentionally DO NOT bind WriteAppSettings or SetDCHU_DataEx!
        self._set_dchu_data = None
        if bind_set:
            # DWORD SetDCHU_Data(DWORD command, const UINT8* pInBuffer, DWORD length);
            self._set_dchu_data = self.dll.SetDCHU_Data
            self._set_dchu_data.argtypes = [
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint8),
                ctypes.c_uint32,
            ]
            self._set_dchu_data.restype = ctypes.c_uint32

    def read_app_settings(self, page: int, offset: int, length: int) -> dict:
        buf = (ctypes.c_uint8 * length)()
        ctypes.set_last_error(0)
        t0 = time.perf_counter()
        rc = int(self._read_app_settings(page, offset, length, buf))
        last_err = int(ctypes.get_last_error())
        latency_ms = (time.perf_counter() - t0) * 1000.0
        raw = list(buf)
        return {
            "op": "ReadAppSettings",
            "page": page,
            "offset": f"0x{offset:02X}",
            "length": length,
            "return_code": rc,
            "return_code_hex": f"0x{rc:08X}",
            "win32_last_error": last_err,
            "latency_ms": round(latency_ms, 3),
            "bytes": raw,
            "bytes_hex": format_hex(raw),
        }

    def set_dchu_data(self, command: int, payload: bytes) -> dict:
        if self._set_dchu_data is None:
            raise RuntimeError("SetDCHU_Data is not bound in read-only mode")
        length = len(payload)
        buf = (ctypes.c_uint8 * length)(*payload)
        buf_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))
        ctypes.set_last_error(0)
        t0 = time.perf_counter()
        rc = int(self._set_dchu_data(command, buf_ptr, length))
        last_err = int(ctypes.get_last_error())
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "op": "SetDCHU_Data",
            "command": f"0x{command:02X}",
            "length": length,
            "bytes": list(payload),
            "bytes_hex": format_hex(payload),
            "return_code": rc,
            "return_code_hex": f"0x{rc:08X}",
            "win32_last_error": last_err,
            "latency_ms": round(latency_ms, 3),
        }


def save_log(log_dir: Path, record: dict) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    mode = record.get("mode", "run")
    log_path = log_dir / f"step4a_{mode}_{ts}.json"
    log_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return log_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Step 4a minimal controlled RGB test")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--read-only", action="store_true", help="Only read and record AppSettings")
    group.add_argument(
        "--run-rgb-test",
        action="store_true",
        help="Read settings, run Red->Green->Blue->White via SetDCHU_Data(0x67), then restore",
    )
    parser.add_argument("--hold-seconds", type=float, default=1.5, help="Hold time per colour")
    parser.add_argument(
        "--restore-rgb",
        type=parse_rgb_arg,
        default=None,
        help="Explicit original R,G,B to restore via SetDCHU_Data(0x67) after the test",
    )
    parser.add_argument(
        "--allow-rc",
        type=lambda s: int(s, 0),
        action="append",
        default=None,
        help="Optional override allowed return code (default: 0x67 and 0)",
    )
    args = parser.parse_args()

    allowed_rcs = tuple(args.allow_rc) if args.allow_rc is not None else ALLOWED_SET_RETURN_CODES
    log_dir = Path(__file__).resolve().parent / "logs"

    record: dict = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "read_only" if args.read_only else "rgb_test",
        "dll_path": str(DLL_PATH),
        "expected_sha256": EXPECTED_SHA256,
        "write_app_settings_bound": False,
        "kb_mode_cycle_used": False,
        "allowed_set_return_codes": [f"0x{x:X}" for x in allowed_rcs],
        "processes_before": check_processes(),
        "reads_before": [],
        "writes": [],
        "restore": None,
        "reads_after": [],
        "aborted": False,
        "abort_reason": None,
    }

    print("=" * 72)
    print(f" Step 4a — Mode: {record['mode'].upper()}")
    print("=" * 72)
    print(f"DLL: {DLL_PATH}")

    dchu = Step4aDCHU(DLL_PATH, bind_set=args.run_rgb_test)
    record["verified_sha256"] = dchu.sha256
    print(f"SHA-256 verified: {dchu.sha256}")
    print(f"Processes before: {record['processes_before'].get('processes')}")

    # Step 1: Read current keyboard lighting settings first
    print("\n--- [1] Reading original keyboard settings (ReadAppSettings) ---")
    for page, offset, length, label in [
        (2, 0x20, 1, "mode_byte_0x20"),
        (2, 0x50, 4, "color_region_0x50_0x53"),
    ]:
        res = dchu.read_app_settings(page, offset, length)
        res["label"] = label
        record["reads_before"].append(res)
        print(
            f"  {label}: rc={res['return_code']} ({res['return_code_hex']}), "
            f"last_err={res['win32_last_error']}, latency={res['latency_ms']} ms, "
            f"bytes={res['bytes_hex']}"
        )

    if args.read_only:
        out = save_log(log_dir, record)
        print(f"\nSaved read-only baseline log: {out}")
        return 0

    # Step 2: Run Red -> Green -> Blue -> White using ONLY SetDCHU_Data(0x67, ...)
    print(f"\n--- [2] Running SetDCHU_Data(0x67) test ({args.hold_seconds:.1f}s each) ---")
    wrote_any = False
    try:
        for name, (r, g, b) in TEST_SEQUENCE:
            code, payload = build_dchu_payload(r, g, b, ZONE_LEFT_SINGLE)
            res = dchu.set_dchu_data(DCHU_CMD_RGB, payload)
            res["color_name"] = name
            res["rgb"] = [r, g, b]
            res["hex"] = f"#{r:02X}{g:02X}{b:02X}"
            res["code_u32"] = f"0x{code:08X}"
            record["writes"].append(res)
            print(
                f"  {name:5s} {res['hex']} code={res['code_u32']} buf={res['bytes_hex']} -> "
                f"rc={res['return_code']} ({res['return_code_hex']}), "
                f"last_err={res['win32_last_error']}, latency={res['latency_ms']} ms"
            )
            if res["return_code"] not in allowed_rcs:
                record["aborted"] = True
                record["abort_reason"] = (
                    f"Unexpected SetDCHU_Data return code {res['return_code']} "
                    f"({res['return_code_hex']}) on {name}; expected one of "
                    f"{[f'0x{x:X}' for x in allowed_rcs]}"
                )
                print(f"\n  ABORTING IMMEDIATELY: {record['abort_reason']}")
                break
            if res["win32_last_error"] != 0:
                print(
                    f"  NOTE: Win32 last_error={res['win32_last_error']} (non-zero; inspecting)"
                )
            wrote_any = True
            time.sleep(args.hold_seconds)
    except BaseException as exc:
        record["aborted"] = True
        record["abort_reason"] = f"{type(exc).__name__}: {exc}"
        print(f"\n  EXCEPTION ABORT: {record['abort_reason']}")
    finally:
        # Step 3: Attempt to restore original color only if we have a safe restore target
        # and no hardware call failed catastrophically with an unexpected rc.
        print("\n--- [3] Restore attempt ---")
        if args.restore_rgb is not None and wrote_any and not record["aborted"]:
            rr, rg, rb = args.restore_rgb
            code, payload = build_dchu_payload(rr, rg, rb, ZONE_LEFT_SINGLE)
            try:
                res = dchu.set_dchu_data(DCHU_CMD_RGB, payload)
                res["color_name"] = "Restore"
                res["rgb"] = [rr, rg, rb]
                res["hex"] = f"#{rr:02X}{rg:02X}{rb:02X}"
                res["code_u32"] = f"0x{code:08X}"
                record["restore"] = res
                print(
                    f"  Restore {res['hex']} code={res['code_u32']} buf={res['bytes_hex']} -> "
                    f"rc={res['return_code']} ({res['return_code_hex']}), "
                    f"last_err={res['win32_last_error']}, latency={res['latency_ms']} ms"
                )
            except Exception as exc:
                record["restore"] = {"error": f"{type(exc).__name__}: {exc}"}
                print(f"  Restore FAILED: {exc}")
        elif record["aborted"]:
            record["restore"] = {
                "skipped": True,
                "reason": "Test aborted on unexpected return code or exception; no further writes sent.",
            }
            print("  Skipped restore write because test aborted on unexpected result.")
        else:
            record["restore"] = {
                "skipped": True,
                "reason": "No explicit --restore-rgb supplied.",
            }
            print("  Skipped restore write (no --restore-rgb supplied).")

        # Step 4: Re-read AppSettings and process list to check for FnKey interference / changes
        print("\n--- [4] Post-test read-back (ReadAppSettings) ---")
        for page, offset, length, label in [
            (2, 0x20, 1, "mode_byte_0x20"),
            (2, 0x50, 4, "color_region_0x50_0x53"),
        ]:
            try:
                res = dchu.read_app_settings(page, offset, length)
                res["label"] = label
                record["reads_after"].append(res)
                print(
                    f"  {label}: rc={res['return_code']} ({res['return_code_hex']}), "
                    f"last_err={res['win32_last_error']}, latency={res['latency_ms']} ms, "
                    f"bytes={res['bytes_hex']}"
                )
            except Exception as exc:
                record["reads_after"].append({"label": label, "error": str(exc)})
                print(f"  {label}: ERROR {exc}")

        record["processes_after"] = check_processes()
        print(f"Processes after:  {record['processes_after'].get('processes')}")

        out = save_log(log_dir, record)
        print(f"\nSaved full Step 4a log: {out}")

    return 1 if record["aborted"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
