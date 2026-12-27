# Step-by-Step Setup Guide

This guide walks you through setting up the RGB controller on:

1. **[Acer Aspire 7 A715-79G (Exact Match)](#path-a-acer-aspire-7-a715-79g-exact-match)** — works out of the box
2. **[Acer Aspire 7 A715-79G (Newer Driver / Different DLL Hash)](#path-b-a715-79g-with-a-different-driver-or-dll-hash)** — update 2 constants and go
3. **[Other Acer / CLEVO Insyde DCHU Laptops](#path-c-other-acer--clevo-laptops-with-the-same-interface)** — check compatibility safely first

> **Safety rule:** Always start with the read-only probe (`dry_run_probe.py`). Do **not** force-run hardware commands if your laptop does not expose `ACPI\CLV0001` (`AcpiBridge.sys`) and a matching `InsydeDCHU.dll`.

---

## Prerequisites (All Users)

1. **Windows 11 (64-bit)** with OEM Control Center / hotkey drivers installed (so `AcpiBridge.sys` and `InsydeDCHU.dll` are already present on your laptop).
2. **64-bit Python 3.10+** — verify in PowerShell:
   ```powershell
   python --version
   python -c "import struct, tkinter; print(struct.calcsize('P') * 8, 'bit OK')"
   ```
   You should see `64 bit OK`. *(32-bit Python cannot load the 64-bit `InsydeDCHU.dll`.)*
3. **Clone the repository:**
   ```powershell
   git clone https://github.com/Sahil1719/acer-aspire-7-a715-79g-rgb.git
   cd acer-aspire-7-a715-79g-rgb
   ```

---

## Path A: Acer Aspire 7 A715-79G (Exact Match)

Follow these steps if your laptop is an **Acer Aspire 7 A715-79G** with `PCI SUBSYS_A5541558` and the matching WHQL `InsydeDCHU.dll`.

### Step 1 — Run the Read-Only Compatibility Probe
```powershell
python dry_run_probe.py
```
Look for:
- `CLEVO A715XX ID match (0xA5541558): True`
- `Active AcpiBridge kernel interface: True`
- `Valid x64 InsydeDCHU.dll + exports: True`

This sends **zero** commands to your keyboard. If your DLL path or SHA-256 differs, jump to **[Path B](#path-b-a715-79g-with-a-different-driver-or-dll-hash)**.

### Step 2 — Run a Visual Hardware Test (Recommended)
```powershell
python step4a_visual_test.py
```
Press **Enter** when ready and watch the keyboard cycle: **RED (5 s) → GREEN (5 s) → BLUE (5 s) → WHITE (5 s) → Restore**.
Verify each colour matches what is printed and every return code is `103 (0x00000067)`.

### Step 3 — Create Your Starter Config
```powershell
Copy-Item config.example.json config.json
```
This defaults to **Smooth Rainbow**, `12 Hz` (smooth and ~40% lighter on `AcpiBridge.sys` kernel work than `20 Hz`), Rec. 709 luminance balancing ON, and Restore-on-Stop ON.

### Step 4 — Calibrate `Fn + *` Auto-Idle (Recommended)
```powershell
python detect_fn_star.py --save
```
During the 20-second window:
1. Press **`Fn + *`** to turn your keyboard backlight **OFF** and wait 2 seconds.
2. Press **`Fn + *`** again to turn it back **ON** and wait 2 seconds.

When it finishes, it automatically saves your verified `idle_rule` (e.g., `page 2, offset 0x50 == 0`) into `config.json`.
Now whenever the backlight is turned off, the app automatically enters **`IDLE`** mode (**0% animation math, 0 hardware writes, ~0.00% CPU**) and resumes as soon as you turn it back on.

### Step 5 — Launch the Controller
```powershell
python app.py
```
Or double-click `Launch RGB Controller.bat`. Click **START** to run the effect.

- Clicking **`×`** hides the window to the **taskbar hidden icons (`^`) tray** while the lighting keeps running.
- Left-click the rainbow ring tray icon (or right-click → **Open Controller**) to reopen the GUI.
- Right-click the tray icon → **Exit (Stop & Quit)** to stop lighting and exit completely.

### Step 6 — Optional: Start Silently on Boot
Create a shortcut in `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\` using PowerShell:

```powershell
$repo = (Get-Location).Path
$pythonw = (Get-Command pythonw).Source
$lnk = Join-Path ([Environment]::GetFolderPath("Startup")) "Acer A715 RGB Controller.lnk"

$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($lnk)
$sc.TargetPath = $pythonw
$sc.Arguments = "`"$repo\app.py`" --auto-start --tray --delay 10"
$sc.WorkingDirectory = $repo
$sc.Save()
```
`--delay 10` waits 10 seconds at login so Control Center / `FnKey.exe` finishes initializing first.

*(Optional A715-79G tip: CLEVO's signed `LaunchFnkey.exe` intentionally delays `FnKey.exe` by 120 seconds on `ASPIREA715-79G`. To start `FnKey.exe` immediately at login without modifying vendor files, create a second Startup shortcut with Target `C:\Windows\explorer.exe` and Arguments `shell:AppsFolder\CLEVOCO.FnhotkeysandOSD_6h6z29zh29qx0!App`.)*

---

## Path B: A715-79G with a Different Driver or DLL Hash

Windows Update or newer Acer Control Center packages can change the DriverStore folder hash (`acpibridge1.inf_amd64_*`) or the `InsydeDCHU.dll` file hash.

### Step 1 — Find Your Installed `InsydeDCHU.dll`
```powershell
Get-ChildItem "C:\Windows\System32\DriverStore\FileRepository" -Filter "InsydeDCHU.dll" -Recurse -ErrorAction SilentlyContinue |
  Select-Object FullName, Length
```
*(Fallback location if absent from DriverStore: `C:\Program Files (x86)\ControlCenter\InsydeDCHU.dll`.)*

### Step 2 — Inspect It Read-Only
```powershell
python dry_run_probe.py --dll "<FULL_PATH_TO_YOUR_InsydeDCHU.dll>"
```
Verify:
- `Arch: x64 (matches Python: True)`
- `Signature: Valid` (prefer **Microsoft Windows Hardware Compatibility Publisher** or **CLEVO CO.**)
- `Required: OK` (`ReadAppSettings`, `SetDCHU_Data`, `WriteAppSettings` present)

Copy the printed **`SHA-256`** value.

### Step 3 — Pin Your Verified Path & Hash
Update these two constants in `dchu_bridge.py` (and in `step4a_visual_test.py` if you run the visual test):
```python
DEFAULT_DLL_PATH = Path(r"<FULL_PATH_TO_YOUR_InsydeDCHU.dll>")
EXPECTED_SHA256 = "<YOUR_VERIFIED_SHA256_UPPERCASE>"
```
Then continue with **Path A, Steps 2–6**.

> **Security tip:** Never disable SHA-256 pinning or download `InsydeDCHU.dll` from random websites. Only use the signed copy already installed by your laptop vendor.

---

## Path C: Other Acer / CLEVO Laptops with the Same Interface

Many Acer/CLEVO/Tongfang-adjacent laptops share the Insyde DCHU bridge (`ACPI\CLV0001`, OEM PCI ID `0x1558`, single-zone keyboard). Follow this checklist before modifying anything:

### Step 1 — Check Your Hardware Interface (Read-Only)
Run in PowerShell:
```powershell
Get-PnpDevice | Where-Object { $_.InstanceId -match "CLV000|PNP0C14|MSFT0001" } |
  Select-Object Status, Class, FriendlyName, InstanceId | Format-Table -AutoSize

Get-CimInstance Win32_PnPEntity |
  Where-Object { $_.PNPDeviceID -match "^PCI\\.*SUBSYS_[0-9A-F]{4}1558" } |
  Select-Object -First 3 Name, PNPDeviceID | Format-List
```

### Step 2 — Check Which Case You Are In

| Result | Supported by This Repo? |
|---|---|
| `ACPI\CLV0001` present + `SUBSYS_XXXX1558` + `InsydeDCHU.dll` present (single-zone RGB) | **Yes, likely compatible** — continue to Step 3 below |
| `ACPI\CLV0001` present, **3-zone** keyboard | **Partially** — `SetDCHU_Data(0x67, ...)` uses zones `0xF0` (Left), `0xF1` (Mid), `0xF2` (Right); `dchu_bridge.py` currently targets single zone `0xF0` |
| **No** `ACPI\CLV0001` — uses a USB HID controller (e.g. ITE `VID_048D` / `perkey_api.dll`) | **No** — this repo is ACPI/DCHU-only, not USB HID |
| White-only (non-RGB) backlight | **No** — colour commands will have no effect |
| Different vendor (Acer NitroSense / PredatorSense WMI, ASUS, Lenovo, HP) | **No** — those use different vendor interfaces |

*(Tip: check `CppKeyboardColour`'s [`ModelIds.h` / `ModelIdentifier.cpp`](https://github.com/DeviceIoControl/CppKeyboardColour) to see if your `SUBSYS_XXXX1558` model ID is listed as `SINGLE_ZONE` + `Insyde`.)*

### Step 3 — Find & Pin Your `InsydeDCHU.dll`
Follow **Path B, Steps 1–3** above.

### Step 4 — Test Safely First (Read-Only + Single Colours)
1. Run `python dry_run_probe.py --dll "<YOUR_DLL_PATH>"` (ignore `CLEVO A715XX ID match: False` if your model ID is different from `0xA554`, as long as `OEM=0x1558`, `Active AcpiBridge kernel interface: True`, and `Valid x64 InsydeDCHU.dll + exports: True`).
2. Test `step4a_visual_test.py` with your updated `DLL_PATH` and `EXPECTED_SHA256`:
   - If every command returns `0x67` (`103`) and **Red → Green → Blue → White** appear accurately in the right order, your keyboard uses the exact same protocol!
   - If colours are swapped (e.g., Red shows Green), adjust the byte order in `build_rgb_packet()` inside `dchu_bridge.py`.
   - If only part of the keyboard lights up (left side only), your laptop is **multi-zone** — adjust `ZONE_LEFT_SINGLE` or send `0xF0`, `0xF1`, and `0xF2`.
   - If `SetDCHU_Data(0x67)` returns a different code or an error, **stop immediately** and inspect your laptop's OEM documentation — do not force writes.

### Step 5 — Calibrate Your Backlight Toggle (`Fn + *` / Hotkey)
Run `python detect_fn_star.py --save` and press your laptop's backlight OFF/ON hotkey twice. Different firmware revisions may use a different `AppSettings` offset (e.g., `0x24` or `0x23` instead of `0x50`). The script auto-detects clean `ON → OFF → ON` toggles and saves the rule to `config.json`.

*(If your laptop's hotkey doesn't flip a byte in `AppSettings`, uncheck **Auto-Idle when backlight OFF** in the GUI and use Start/Stop from the tray menu instead.)*

### Step 6 — Run Tests & Start
```powershell
python -m unittest discover -s tests -v
python app.py --smoke-test 6 --rate 12
python app.py
```

---

## Quick Troubleshooting

| Symptom | Cause / Fix |
|---|---|
| `64-bit Python is required` | You are running 32-bit Python. Install 64-bit Python 3.10+. |
| `Vendor DLL not found` or `SHA-256 mismatch` | Your DriverStore folder hash or DLL version differs. Follow **Path B**. |
| `HALTED` badge after 3 errors | Safety stop triggered by unexpected return codes / `GetLastError != 0`. Check `logs\rgb_controller.log`. |
| Stuck in `IDLE` while keyboard is ON | `idle_rule` in `config.json` doesn't match your firmware. Re-run `python detect_fn_star.py --save` or delete `idle_rule` from `config.json`. |
| Noticeable stepping on fast `Rainbow Breathing` | Bump **Hardware Update Rate** slider from `12 Hz` to `15–20 Hz` (keep `12 Hz` for `Smooth Rainbow`). |
| Want to undo everything | Right-click tray icon → **Exit (Stop & Quit)** and delete any `.lnk` shortcut from `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\`. |
