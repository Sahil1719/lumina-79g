# Lumina 79G

[![CI](https://github.com/Sahil1719/lumina-79g/actions/workflows/ci.yml/badge.svg)](https://github.com/Sahil1719/lumina-79g/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Sahil1719/lumina-79g?label=release)](https://github.com/Sahil1719/lumina-79g/releases/latest)
![Platform](https://img.shields.io/badge/platform-Windows%2011%20x64-0078D6?logo=windows)
![Python](https://img.shields.io/badge/python-3.10%2B%20(64--bit)-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-zero%20(stdlib%20only)-2ECC71)
![License](https://img.shields.io/badge/license-MIT-blue)

A lightweight, **zero-dependency** Windows 11 RGB keyboard controller for the **Acer Aspire 7 A715-79G** (CLEVO `A715XX` / `SUBSYS_A5541558`, single-zone RGB).

It uses the laptop's existing Microsoft WHQL-signed `InsydeDCHU.dll` (`SetDCHU_Data(0x67, ...)` only) — **no raw Embedded Controller (EC) writes, no driver replacements, no firmware changes, and no third-party Python packages.**

<p align="center">
  <img src="docs/screenshot.png" alt="Acer Aspire 7 A715-79G RGB Controller GUI" width="540" />
</p>

---

## Features

- **5 lighting modes** driven by a single monotonic clock with jump-free **phase accumulators** (digital NCO pattern):
  - **Smooth Rainbow** — continuous HSV `0° → 360°` sweep at constant max brightness
  - **Rainbow Breathing** — synchronized sinusoidal breathing envelope + rainbow hue progression
  - **Single Colour Breathing** — smooth sinusoidal fade on any custom RGB/hex colour
  - **Static Colour** — steady colour with instant hex/picker updates
  - **Colour Cycle** — smooth hold + cosine-eased transitions across 8 spectrum stops
- **Rec. 709 luminance balancing** so yellow/green/cyan don't overpower red/blue
- **Native Win32 system tray** (`Shell_NotifyIconW`, custom 32×32 rainbow ring icon) — closing `×` hides to the taskbar's hidden icons menu while lighting keeps running
- **Automatic 3-state power optimization** (`RUNNING` / `IDLE` / `STOPPED`, plus `HALTED` safety lock):
  - Detects keyboard backlight OFF via **`Fn + *`** (calibrated read-only `ReadAppSettings` rule) and enters **`IDLE`** with **0 animation math** and **0 hardware writes**
  - Resumes automatically when **`Fn + *`** turns the backlight back ON
- **Single-instance mutex** + optional `--tray`, `--auto-start`, and `--delay SECONDS` flags for silent boot startup
- **Safety-first hardware layer** — SHA-256 verification before `WinDLL`, `POINTER(c_uint8)` binary buffers, strict `0x67` return-code + `GetLastError() == 0` checks, duplicate write suppression, 3-failure halt, and rotating logs

---

## Real-World Footprint (Measured on A715-79G)

Measured on a live `pythonw.exe` instance running continuously for **~29 hours**:

| Metric | Value |
|---|---|
| RAM (Working Set / Private) | **22.8 MB / 19.9 MB** *(compare: `FnKey.exe` ≈ 101 MB)* |
| Live CPU in `IDLE` (`Fn + *` OFF) | **0.00%** |
| Avg CPU over 29 h (at `20 Hz`) | **2.39% of 1 core** (**0.15%** total on 16 threads) |
| Where active CPU time goes | **97%** kernel (`AcpiBridge.sys` / ACPI `_DSM`), **3%** Python |
| Avg `SetDCHU_Data(0x67)` latency | **~6.6–10.6 ms** |

> At **`12 Hz`** (default in `config.example.json`), `Smooth Rainbow` on a `10 s` loop steps only `3.0°` of hue per frame (`~12/255` avg channel step) while cutting `AcpiBridge.sys` kernel calls by **~40%** compared to `20 Hz`.

---

## Architecture & Hardware Protocol

```text
Tkinter GUI (polled @ 10 Hz only while visible)  /  Win32 System Tray (ctypes)
                              │
                RGBScheduler (single writer thread, 5–25 Hz)
                  ├── AnimationEngine (dual phase accumulators)
                  ├── Backlight idle probe (ReadAppSettings @ 0.5 s)
                  └── Duplicate suppression + 3-failure halt + rotating log
                              │
                 InsydeDCHUBridge (SHA-256 verified WHQL x64 DLL)
                              │  SetDCHU_Data(0x67, [G, R, B, 0xF0], 4)
                              ▼
                 AcpiBridge.sys v1.0.0.8 (ACPI\CLV0001\1)
                              │  ACPI _DSM
                              ▼
             Embedded Controller → Single-Zone RGB Backlight
```

| Parameter | Value |
|---|---|
| Verified platform | Acer Aspire A715-79G (`PCI SUBSYS_A5541558`, CLEVO `A715XX`, single-zone) |
| ACPI bridge interface | `ACPI\CLV0001\1` · GUID `{86994c74-ad43-4812-b7e7-0c420b5c5fd7}` |
| Command | `SetDCHU_Data(0x67, buffer, 4)` with little-endian `[G, R, B, 0xF0]` |
| Expected return code | `0x67` (`103`) with `GetLastError() == 0` |
| `ReadAppSettings` | Returns `0x1000` (`4096`); used read-only for baseline & `Fn + *` idle detection |
| Not used | `WriteAppSettings`, `SetDCHU_DataEx`, `perkey_api.dll` (HID-only), raw EC writes |

> **Why single-zone?** `perkey_api.dll` and `LineLEDAPI.dll` bundled in generic CLEVO packages only target USB HID controllers (`SETUPAPI.dll` + `HID.DLL`). The A715-79G (`0xA554`) routes lighting through `AcpiBridge.sys` with a single zone (`0xF0`), so spatial left-to-right per-key waves are not supported by hardware.

---

## Quick Start

> **New here or using a different laptop?** Follow the full step-by-step **[Setup Guide](docs/SETUP_GUIDE.md)** — it covers:
> - **Path A:** Exact match (Acer Aspire 7 A715-79G)
> - **Path B:** A715-79G with a newer driver / different `InsydeDCHU.dll` hash
> - **Path C:** Other Acer / CLEVO Insyde DCHU laptops (compatibility checklist & safe bring-up)

### Requirements
- Windows 11 (x64) on an Acer Aspire 7 A715-79G with Acer Control Center / `AcpiBridge.sys` installed
- **64-bit Python 3.10+** (standard library only — `tkinter`, `ctypes`, `colorsys`)

### Run

```powershell
git clone https://github.com/Sahil1719/lumina-79g.git
cd lumina-79g

# Copy starter config (optional)
Copy-Item config.example.json config.json

# Launch GUI (or double-click "Launch RGB Controller.bat")
python app.py

# Launch silently in the taskbar hidden icons tray with lighting active
pythonw app.py --auto-start --tray

# Offline preview without touching hardware
python app.py --dry-run

# Headless 6-second hardware smoke test at 12 Hz (restores on exit)
python app.py --smoke-test 6 --rate 12
```

### Calibrate `Fn + *` Auto-Idle (Recommended)

Run the read-only detector once to record the exact `AppSettings` byte your firmware toggles on `Fn + *`:

```powershell
python detect_fn_star.py --save
```

During the 20-second window, press **`Fn + *`** to turn the backlight **OFF** (wait 2 s), then press **`Fn + *`** to turn it back **ON** (wait 2 s). The verified toggle rule (e.g. `page 2, offset 0x50 == 0x00` on BIOS `1.07.02RAC13`) is saved to `config.json`. Restart the tray app to activate.

### Silent Boot Auto-Start (Windows Startup Folder)

Create a shortcut in `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\` targeting `pythonw.exe` with arguments:

```text
"<path-to-repo>\app.py" --auto-start --tray --delay 10
```

`--delay 10` lets Control Center 3.0 / `FnKey.exe` initialize first.

> **Tip (A715-79G 120 s `FnKey.exe` delay):** CLEVO's signed `LaunchFnkey.exe` contains a hardcoded `ASPIREA715-79G → SetDelayTime=120` wait before launching `FnKey.exe`. To start `FnKey.exe` immediately at login without modifying vendor files, add a Startup shortcut pointing to `C:\Windows\explorer.exe` with arguments `shell:AppsFolder\CLEVOCO.FnhotkeysandOSD_6h6z29zh29qx0!App`.

---

## Project Layout

| File | Purpose |
|---|---|
| `app.py` | Entry point (GUI, `--dry-run`, `--auto-start`, `--tray`, `--delay`, `--smoke-test`, `--rate`, single-instance mutex) |
| `color_math.py` | HSV→RGB, sinusoidal breathing wave, Rec. 709 luminance balancing, hex parser |
| `effects.py` | Single-clock `AnimationEngine` with dual phase accumulators & 5 modes |
| `dchu_bridge.py` | SHA-256 verified `InsydeDCHU.dll` wrapper (`POINTER(c_uint8)`) + `DryRunBridge` + `IdleRule` |
| `scheduler.py` | Dedicated rate-limited writer thread (`RUNNING`/`IDLE`/`STOPPED`/`HALTED`), duplicate skip, rotating log |
| `tray.py` | Zero-dependency native Win32 `Shell_NotifyIconW` system tray helper |
| `gui.py` | Dark-themed Tkinter GUI with live colour preview, sliders, telemetry & close-to-tray |
| `detect_fn_star.py` | Read-only `Fn + *` toggle detector (`--save` writes `idle_rule` into `config.json`) |
| `dry_run_probe.py` | Read-only hardware/interface/DLL compatibility inspector (never calls `DllMain` or hardware) |
| `step4a_test.py` / `step4a_visual_test.py` | Minimal controlled R/G/B/W verification scripts used during hardware bring-up |
| `tests/test_suite.py` | 17 offline unit, smoothness, scheduler, auto-idle, GUI, and tray tests |
| `docs/SETUP_GUIDE.md` | Step-by-step setup guide for A715-79G and other compatible Acer/CLEVO laptops |

---

## Testing & Packaging

```powershell
# Run full offline test suite (17 tests)
python -m unittest discover -s tests -v

# Optional: package as a standalone Windows .exe
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name "AcerA715-RGB" app.py
```

The packaged `.exe` still loads your laptop's own DriverStore `InsydeDCHU.dll` at runtime — no vendor DLL is bundled.

---

## Troubleshooting & Rollback

- **DLL path / SHA-256 mismatch:** Newer Acer/CLEVO driver updates can change the `acpibridge1.inf_amd64_*` DriverStore folder or DLL hash. Run `python dry_run_probe.py` to inspect your installed `InsydeDCHU.dll` path, signature, and hash before updating `DEFAULT_DLL_PATH` / `EXPECTED_SHA256` in `dchu_bridge.py`.
- **Disable boot auto-start / rollback:** Close the app via **Tray icon → Exit (Stop & Quit)** and delete the `.lnk` shortcut from `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\`. No drivers, DLLs, registry keys, BIOS, or EC firmware are ever modified.

---

## Credits & Disclaimer

- Hardware `SetDCHU_Data(0x67, ...)` protocol reference from [DeviceIoControl/CppKeyboardColour](https://github.com/DeviceIoControl/CppKeyboardColour).
- Windows DCHU A715-79G inspiration from [mogantipraneet/Acer-Aspire-7-A715-79G-RGB](https://github.com/mogantipraneet/Acer-Aspire-7-A715-79G-RGB).
- This is an unofficial project not affiliated with Acer, CLEVO, or Insyde. Proprietary binaries (`InsydeDCHU.dll`) are **not** redistributed. See [SECURITY.md](SECURITY.md) for the hardware safety policy.

Licensed under the [MIT License](LICENSE).
