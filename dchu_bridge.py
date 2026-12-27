"""Stage 3: Verified InsydeDCHU.dll bridge for Acer Aspire 7 A715-79G.

Safety invariants:
- Verifies SHA-256 of Microsoft WHQL-signed Build A InsydeDCHU.dll before loading.
- Uses POINTER(ctypes.c_uint8) binary buffers (never ctypes.c_char_p).
- Binds ONLY ReadAppSettings (baseline read) and SetDCHU_Data (command 0x67).
- Never binds or calls WriteAppSettings, SetDCHU_DataEx, or undocumented animations.
- Validates every SetDCHU_Data return code strictly against 0x67 (103) and
  GetLastError() == 0.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import hashlib
from pathlib import Path
import struct
import threading
import time
from typing import Protocol

from color_math import RGB

DEFAULT_DLL_PATH = Path(
    r"C:\Windows\System32\DriverStore\FileRepository"
    r"\acpibridge1.inf_amd64_6172acb3e289f51f\InsydeDCHU.dll"
)
EXPECTED_SHA256 = "430D522C811A5DF1037D07714C47316967C015391985E3F9A0915EEFC46D328F"

DCHU_CMD_RGB = 0x67
ZONE_LEFT_SINGLE = 0xF0  # Single-zone A715XX addresses entire keyboard via 0xF0
EXPECTED_SET_RC = 0x67
EXPECTED_READ_RC = 0x1000  # Verified 4096 return value on this system


class DCHUError(RuntimeError):
    """Raised when InsydeDCHU.dll fails verification or returns an unexpected code."""


@dataclass(frozen=True)
class WriteResult:
    rgb: RGB
    return_code: int
    win32_last_error: int
    latency_ms: float
    payload: bytes


@dataclass(frozen=True)
class BaselineSettings:
    mode_byte: int | None
    raw_0x50_0x53: tuple[int, ...]
    restore_candidate: RGB | None
    note: str


@dataclass(frozen=True)
class IdleRule:
    """Verified read-only AppSettings rule indicating when keyboard backlight is OFF."""

    page: int
    offset: int
    off_values: tuple[int, ...]

    def matches_off(self, value: int) -> bool:
        return int(value) in self.off_values

    def to_dict(self) -> dict:
        return {
            "page": self.page,
            "offset": self.offset,
            "off_values": list(self.off_values),
        }

    @classmethod
    def from_dict(cls, raw: object) -> IdleRule | None:
        if not isinstance(raw, dict):
            return None
        try:
            page = int(raw["page"])
            offset = int(raw["offset"])
            off_vals = tuple(int(v) for v in raw["off_values"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (0 <= page <= 3 and 0 <= offset <= 255 and off_vals):
            return None
        return cls(page=page, offset=offset, off_values=off_vals)

    def describe(self) -> str:
        vals = ", ".join(f"0x{v:02X}" for v in self.off_values)
        return f"page {self.page} [0x{self.offset:02X}] in ({vals})"


class KeyboardBridge(Protocol):
    """Minimal protocol implemented by both InsydeDCHUBridge and DryRunBridge."""

    is_dry_run: bool
    dll_path: str

    def read_baseline(self) -> BaselineSettings: ...
    def read_byte(self, page: int, offset: int) -> int: ...
    def set_color(self, color: RGB) -> WriteResult: ...


def build_rgb_packet(color: RGB, zone: int = ZONE_LEFT_SINGLE) -> tuple[int, bytes]:
    """Encode RGB into CLEVO/Insyde 32-bit little-endian command buffer [G, R, B, Zone]."""
    b8r8g8 = ((color.b & 0xFF) << 16) | ((color.r & 0xFF) << 8) | (color.g & 0xFF)
    code = ((zone & 0xFF) << 24) | b8r8g8
    return code, struct.pack("<I", code)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


class InsydeDCHUBridge:
    """Thread-safe wrapper over verified WHQL Build A InsydeDCHU.dll."""

    is_dry_run = False

    def __init__(
        self,
        dll_path: Path = DEFAULT_DLL_PATH,
        expected_sha256: str = EXPECTED_SHA256,
        zone: int = ZONE_LEFT_SINGLE,
    ) -> None:
        if struct.calcsize("P") * 8 != 64:
            raise DCHUError("64-bit Python is required to load x64 InsydeDCHU.dll.")
        if not dll_path.exists():
            raise DCHUError(f"Vendor DLL not found: {dll_path}")

        actual = sha256_file(dll_path)
        if actual != expected_sha256.upper():
            raise DCHUError(
                f"InsydeDCHU.dll SHA-256 mismatch!\n"
                f"Expected: {expected_sha256.upper()}\n"
                f"Actual:   {actual}"
            )

        self.dll_path = str(dll_path)
        self.sha256 = actual
        self.zone = zone & 0xFF
        self._io_lock = threading.Lock()

        self._dll = ctypes.WinDLL(str(dll_path), use_last_error=True)

        # ReadAppSettings(DWORD dwPage, DWORD dwOffset, DWORD dwLength, UINT8* pOutBuffer)
        self._read_fn = self._dll.ReadAppSettings
        self._read_fn.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint8),
        ]
        self._read_fn.restype = ctypes.c_uint32

        # SetDCHU_Data(DWORD command, const UINT8* pInBuffer, DWORD length)
        self._set_fn = self._dll.SetDCHU_Data
        self._set_fn.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_uint32,
        ]
        self._set_fn.restype = ctypes.c_uint32

        # Deliberately do NOT bind WriteAppSettings or SetDCHU_DataEx.

    def _read_app_settings(self, page: int, offset: int, length: int) -> bytes:
        buf = (ctypes.c_uint8 * length)()
        with self._io_lock:
            ctypes.set_last_error(0)
            rc = int(self._read_fn(page, offset, length, buf))
            err = int(ctypes.get_last_error())
        if rc != EXPECTED_READ_RC or err != 0:
            raise DCHUError(
                f"ReadAppSettings(page={page}, offset=0x{offset:02X}, len={length}) "
                f"returned rc=0x{rc:08X} ({rc}), last_error={err}"
            )
        return bytes(buf)

    def read_byte(self, page: int, offset: int) -> int:
        """Read a single AppSettings byte (read-only, ~0.05 ms)."""
        return int(self._read_app_settings(page, offset, 1)[0])

    def read_baseline(self) -> BaselineSettings:
        """Read current AppSettings bytes (read-only) for logging and best-effort restore."""
        mode_raw = self._read_app_settings(2, 0x20, 1)
        color_raw = self._read_app_settings(2, 0x50, 4)
        mode_byte = mode_raw[0] if mode_raw else None
        raw_tuple = tuple(color_raw)
        # Best-effort assumption: 0x51=G, 0x52=R, 0x53=B (WriteAppSettings is never called).
        restore = RGB(raw_tuple[2], raw_tuple[1], raw_tuple[3]) if len(raw_tuple) == 4 else None
        return BaselineSettings(
            mode_byte=mode_byte,
            raw_0x50_0x53=raw_tuple,
            restore_candidate=restore,
            note="Read-only AppSettings baseline; restore colour is best-effort [0x52=R, 0x51=G, 0x53=B].",
        )

    def set_color(self, color: RGB) -> WriteResult:
        """Send a single verified SetDCHU_Data(0x67, [G, R, B, Zone], 4) command."""
        _, payload = build_rgb_packet(color, zone=self.zone)
        buf = (ctypes.c_uint8 * 4)(*payload)
        ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))

        with self._io_lock:
            ctypes.set_last_error(0)
            t0 = time.perf_counter()
            rc = int(self._set_fn(DCHU_CMD_RGB, ptr, 4))
            err = int(ctypes.get_last_error())
            latency_ms = (time.perf_counter() - t0) * 1000.0

        if rc != EXPECTED_SET_RC or err != 0:
            raise DCHUError(
                f"SetDCHU_Data(0x67, {color.to_hex()}) failed: "
                f"rc=0x{rc:08X} ({rc}), last_error={err}, expected=0x{EXPECTED_SET_RC:02X}"
            )
        return WriteResult(
            rgb=color,
            return_code=rc,
            win32_last_error=err,
            latency_ms=latency_ms,
            payload=payload,
        )


class DryRunBridge:
    """No-op hardware bridge for testing, offline preview, and unit tests."""

    is_dry_run = True

    def __init__(self, fail_next: int = 0) -> None:
        self.dll_path = "(Dry-Run — no hardware)"
        self.history: list[tuple[RGB, bytes]] = []
        self._fail_next = fail_next
        self._simulated_bytes: dict[tuple[int, int], int] = {(2, 0x24): 1, (2, 0x23): 2}
        self._lock = threading.Lock()

    def set_simulated_byte(self, page: int, offset: int, value: int) -> None:
        with self._lock:
            self._simulated_bytes[(page, offset)] = int(value) & 0xFF

    def read_byte(self, page: int, offset: int) -> int:
        with self._lock:
            return self._simulated_bytes.get((page, offset), 0)

    def read_baseline(self) -> BaselineSettings:
        return BaselineSettings(
            mode_byte=0x08,
            raw_0x50_0x53=(0x00, 0x00, 0x7F, 0xC8),
            restore_candidate=RGB(127, 0, 200),
            note="Simulated dry-run baseline.",
        )

    def set_color(self, color: RGB) -> WriteResult:
        _, payload = build_rgb_packet(color)
        with self._lock:
            if self._fail_next > 0:
                self._fail_next -= 1
                raise DCHUError(f"Simulated DCHU failure on {color.to_hex()}")
            self.history.append((color, payload))
        return WriteResult(
            rgb=color,
            return_code=EXPECTED_SET_RC,
            win32_last_error=0,
            latency_ms=0.05,
            payload=payload,
        )
