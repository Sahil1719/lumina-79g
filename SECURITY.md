# Security & Hardware Safety Policy

This project is a **local, offline Windows utility** with zero network connections, zero telemetry, and zero third-party Python dependencies.

## Hardware Safety Guarantees

- **Vendor interface only:** Communicates exclusively through the laptop's existing Microsoft WHQL-signed `InsydeDCHU.dll` (`AcpiBridge.sys` / ACPI `_DSM`).
- **Strict command surface:** Binds only `ReadAppSettings` (read-only baseline & `Fn + *` backlight-state check) and `SetDCHU_Data(0x67, ...)` (verified RGB write). Never calls `WriteAppSettings`, `SetDCHU_DataEx`, or undocumented firmware animation opcodes.
- **No risky low-level access:** Never writes raw Embedded Controller (EC) registers, never modifies BIOS/UEFI or EC firmware, never disables or replaces Acer/Insyde drivers, and never requires administrator privileges.
- **DLL integrity pinning:** Verifies the SHA-256 hash of `InsydeDCHU.dll` before calling `ctypes.WinDLL`.
- **Fail-safe writer:** All writes go through a single rate-limited thread (`5–25 Hz`, default `12 Hz` in `config.example.json`) that validates every return code (`0x67`) and `GetLastError() == 0`, halting immediately after 3 consecutive failures.
- **No vendor binaries distributed:** `InsydeDCHU.dll` is **not** included in this repository (`.gitignore` excludes `*.dll` and `*.sys`).

## Reporting an Issue

If you encounter a safety issue, unexpected return code, or bug, please open an issue on the GitHub repository with your BIOS version, `AcpiBridge.sys` driver version, and the sanitized error snippet (remove any local usernames or paths from logs first).
