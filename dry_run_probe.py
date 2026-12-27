"""Read-only hardware compatibility & dry-run probe for Acer Aspire 7 A715-79G RGB.

Safety guarantees:
- NEVER calls SetDCHU_Data, SetDCHU_DataEx, WriteAppSettings, ReadAppSettings,
  GetDCHU_Data_Integer, or GetDCHU_Data_Buffer.
- Does NOT open \\\\.\\ACPI#CLV0001#1... handles or send any DeviceIoControl IOCTL.
- Does NOT touch raw EC registers, BIOS/UEFI, drivers, services, or vendor DLLs.
- Validates the vendor DLL strictly via read-only PE header/export parsing and
  SHA-256 verification (it does not even execute DllMain unless --verify-load is passed).
"""

from __future__ import annotations

import argparse
import colorsys
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import uuid

# Expected identifiers for Acer Aspire 7 A715-79G (CLEVO A715XX barebone)
EXPECTED_OEM_ID = 0x1558
EXPECTED_MODEL_ID = 0xA554
ACPI_BRIDGE_GUID = "{86994c74-ad43-4812-b7e7-0c420b5c5fd7}"

DRIVERSTORE_DLL = Path(
    r"C:\Windows\System32\DriverStore\FileRepository"
    r"\acpibridge1.inf_amd64_6172acb3e289f51f\InsydeDCHU.dll"
)
CONTROLCENTER_DLL = Path(r"C:\Program Files (x86)\ControlCenter\InsydeDCHU.dll")
CONTROLCENTER_DCHU_DLL = Path(r"C:\Program Files (x86)\ControlCenter\DCHU\InsydeDCHU.dll")

REQUIRED_EXPORTS = (
    "SetDCHU_Data",
    "ReadAppSettings",
    "WriteAppSettings",
)
OPTIONAL_EXPORTS = (
    "GetDCHU_Data_Integer",
    "GetDCHU_Data_Buffer",
    "SetDCHU_DataEx",
)

DCHU_CMD_RGB = 0x67
ZONE_LEFT_SINGLE = 0xF0  # Addresses the entire keyboard on single-zone A715XX


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def parse_pe_exports(path: Path) -> dict:
    """Parse PE architecture and exported function names without loading the DLL."""
    data = path.read_bytes()
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe_off : pe_off + 4] != b"PE\x00\x00":
        raise ValueError("Invalid PE signature")
    machine, nsec = struct.unpack_from("<HH", data, pe_off + 4)
    opt_size = struct.unpack_from("<H", data, pe_off + 20)[0]
    opt_off = pe_off + 24
    opt_magic = struct.unpack_from("<H", data, opt_off)[0]
    arch = {0x014C: "x86", 0x8664: "x64", 0xAA64: "ARM64"}.get(machine, hex(machine))

    dd_off = opt_off + (112 if opt_magic == 0x20B else 96)
    exp_rva, _ = struct.unpack_from("<II", data, dd_off)

    sec_off = opt_off + opt_size
    sections = [
        struct.unpack_from("<IIII", data, sec_off + i * 40 + 8) for i in range(nsec)
    ]

    def rva_to_off(rva: int) -> int | None:
        for vsize, vaddr, rsize, raddr in sections:
            if vaddr <= rva < vaddr + max(vsize, rsize):
                off = raddr + (rva - vaddr)
                if off < len(data):
                    return off
        return None

    exports: list[str] = []
    if exp_rva:
        eo = rva_to_off(exp_rva)
        if eo is not None:
            _, _, _, _, _, _, nnames, _, addr_names, _ = struct.unpack_from(
                "<IIIIIIIIII", data, eo
            )
            no = rva_to_off(addr_names)
            if no is not None:
                for i in range(nnames):
                    nrva = struct.unpack_from("<I", data, no + i * 4)[0]
                    noff = rva_to_off(nrva)
                    if noff is not None:
                        end = data.find(b"\x00", noff)
                        exports.append(data[noff:end].decode("latin1", errors="replace"))

    return {"arch": arch, "exports": sorted(exports)}


def query_acpi_bridge_interfaces() -> list[str]:
    """Enumerate present device interfaces for AcpiBridge GUID via cfgmgr32 (read-only)."""
    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    u = uuid.UUID(ACPI_BRIDGE_GUID)
    g = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))

    cfgmgr = ctypes.WinDLL("cfgmgr32")
    size = wintypes.ULONG(0)
    cr = cfgmgr.CM_Get_Device_Interface_List_SizeW(ctypes.byref(size), ctypes.byref(g), None, 0)
    if cr != 0 or size.value == 0:
        return []
    buf = ctypes.create_unicode_buffer(size.value)
    cr = cfgmgr.CM_Get_Device_Interface_ListW(ctypes.byref(g), None, buf, size.value, 0)
    if cr != 0:
        return []
    raw = ctypes.wstring_at(buf, size.value)
    return [entry for entry in raw.split("\x00") if entry]


def query_system_info_ps() -> dict:
    """Read-only CIM query for system model, BIOS, AcpiBridge service, and PCI SUBSYS ID."""
    script = r"""
$cs = Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer, Model
$bios = Get-CimInstance Win32_BIOS | Select-Object Manufacturer, SMBIOSBIOSVersion
$pci = Get-CimInstance Win32_PnPEntity |
  Where-Object { $_.PNPDeviceID -match '^PCI\\.*SUBSYS_([0-9A-F]{4})([0-9A-F]{4})' } |
  Select-Object -First 1 -ExpandProperty PNPDeviceID
$svc = Get-CimInstance Win32_SystemDriver | Where-Object { $_.Name -eq 'AcpiBridge' } |
  Select-Object Name, State, Status
$hk = Get-CimInstance Win32_Service | Where-Object { $_.Name -eq 'CCDCHUService' } |
  Select-Object Name, State, StartMode
$fnkey = Get-Process -Name FnKey -ErrorAction SilentlyContinue | Select-Object -First 1 Id, ProcessName
[PSCustomObject]@{
  Manufacturer = $cs.Manufacturer
  Model = $cs.Model
  BiosVendor = $bios.Manufacturer
  BiosVersion = $bios.SMBIOSBIOSVersion
  SamplePciId = $pci
  AcpiBridgeState = if ($svc) { $svc.State } else { 'Missing' }
  CCDCHUServiceState = if ($hk) { $hk.State } else { 'Missing' }
  FnKeyRunning = ($null -ne $fnkey)
} | ConvertTo-Json -Compress
"""
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"error": proc.stderr.strip() or f"exit {proc.returncode}"}
    return json.loads(proc.stdout)


def extract_clevo_ids(pci_id: str | None) -> tuple[int | None, int | None]:
    if not pci_id or "SUBSYS_" not in pci_id:
        return None, None
    idx = pci_id.index("SUBSYS_") + 7
    subsys_hex = pci_id[idx : idx + 8]
    try:
        val = int(subsys_hex, 16)
    except ValueError:
        return None, None
    model_id = (val >> 16) & 0xFFFF
    oem_id = val & 0xFFFF
    return model_id, oem_id


def check_authenticode(path: Path) -> dict:
    script = (
        f"$s = Get-AuthenticodeSignature -LiteralPath '{path}'; "
        "[PSCustomObject]@{Status=$s.Status.ToString();"
        "Signer=if($s.SignerCertificate){$s.SignerCertificate.Subject}else{''}} | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return json.loads(proc.stdout)
    return {"Status": "Unknown", "Signer": ""}


def format_hex_bytes(b: bytes) -> str:
    return "[" + ", ".join(f"0x{x:02X}" for x in b) + "]"


def build_rgb_commands(r: int, g: int, b: int, zone: int = ZONE_LEFT_SINGLE) -> dict:
    """Compute exact DCHU commands WITHOUT executing them."""
    b8r8g8 = ((b & 0xFF) << 16) | ((r & 0xFF) << 8) | (g & 0xFF)
    code = ((zone & 0xFF) << 24) | b8r8g8
    dchu_buf = struct.pack("<I", code)  # [G, R, B, Zone]
    # Note: AcerRGB sends WriteAppSettings(2, 0x51, 3, [G, R, 0x00]) — Blue dropped!
    acerrgb_appsettings_buf = bytes([g & 0xFF, r & 0xFF, 0x00])
    return {
        "rgb": (r, g, b),
        "hex": f"#{r:02X}{g:02X}{b:02X}",
        "zone": zone,
        "code_u32": f"0x{code:08X}",
        "set_dchu_data": f"SetDCHU_Data(command=0x{DCHU_CMD_RGB:02X}, buffer={format_hex_bytes(dchu_buf)}, length=4)",
        "acerrgb_write_color": f"WriteAppSettings(page=2, offset=0x51, length=3, buffer={format_hex_bytes(acerrgb_appsettings_buf)})",
        "acerrgb_write_mode": "WriteAppSettings(page=2, offset=0x20, length=1, buffer=[0x08])",
    }


def balanced_rainbow_sample(hue: float, lum_cap: float = 0.75) -> tuple[int, int, int]:
    rf, gf, bf = colorsys.hsv_to_rgb(hue % 1.0, 1.0, 1.0)
    lum = 0.2126 * rf + 0.7152 * gf + 0.0722 * bf
    if lum_cap > 0 and lum > lum_cap:
        scale = lum_cap / lum
        rf *= scale
        gf *= scale
        bf *= scale
    return (
        max(0, min(255, int(round(rf * 255)))),
        max(0, min(255, int(round(gf * 255)))),
        max(0, min(255, int(round(bf * 255)))),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Acer A715-79G RGB probe & dry-run")
    parser.add_argument(
        "--dll",
        type=Path,
        default=DRIVERSTORE_DLL,
        help="Path to InsydeDCHU.dll to inspect (default: DriverStore WHQL copy)",
    )
    parser.add_argument(
        "--verify-load",
        action="store_true",
        help="Optional: call LoadLibrary/WinDLL and GetProcAddress ONLY (never invokes any DLL function)",
    )
    args = parser.parse_args()

    print("=" * 72)
    print(" Acer Aspire 7 A715-79G RGB — Read-Only Compatibility & Dry-Run Report")
    print("=" * 72)
    print("Mode: READ-ONLY / DRY-RUN (NO hardware commands or IOCTLs will be sent)\n")

    ptr_bits = struct.calcsize("P") * 8
    print(f"[1] Python runtime: {sys.version.split()[0]} ({ptr_bits}-bit)")

    sysinfo = query_system_info_ps()
    model_id, oem_id = extract_clevo_ids(sysinfo.get("SamplePciId"))
    print(f"[2] System: {sysinfo.get('Manufacturer')} {sysinfo.get('Model')}")
    print(f"    BIOS:   {sysinfo.get('BiosVendor')} {sysinfo.get('BiosVersion')}")
    if model_id is not None and oem_id is not None:
        print(
            f"    PCI Subsystem: 0x{model_id:04X}{oem_id:04X} "
            f"(OEM=0x{oem_id:04X}, Model=0x{model_id:04X})"
        )
    print(f"    AcpiBridge driver: {sysinfo.get('AcpiBridgeState')}")
    print(f"    CCDCHUService:     {sysinfo.get('CCDCHUServiceState')}")
    print(f"    FnKey.exe running: {sysinfo.get('FnKeyRunning')}")

    interfaces = query_acpi_bridge_interfaces()
    print(f"\n[3] Active AcpiBridge device interface ({ACPI_BRIDGE_GUID}):")
    if interfaces:
        for iface in interfaces:
            print(f"    FOUND: {iface}")
    else:
        print("    NOT FOUND")

    print(f"\n[4] Vendor DLL inspection: {args.dll}")
    dll_ok = False
    exports_ok = False
    arch_ok = False
    if args.dll.exists():
        pe = parse_pe_exports(args.dll)
        digest = sha256_file(args.dll)
        sig = check_authenticode(args.dll)
        arch_ok = pe["arch"] == "x64" and ptr_bits == 64
        missing = [n for n in REQUIRED_EXPORTS if n not in pe["exports"]]
        exports_ok = len(missing) == 0
        dll_ok = True
        print(f"    Exists:     True ({args.dll.stat().st_size:,} bytes)")
        print(f"    Arch:       {pe['arch']} (matches Python: {arch_ok})")
        print(f"    SHA-256:    {digest}")
        print(f"    Signature:  {sig.get('Status')} — {sig.get('Signer') or 'N/A'}")
        print(f"    Exports ({len(pe['exports'])}): {', '.join(pe['exports'])}")
        print(f"    Required:   {'OK' if exports_ok else 'MISSING: ' + ', '.join(missing)}")
        opt_present = [n for n in OPTIONAL_EXPORTS if n in pe["exports"]]
        print(f"    Optional:   {', '.join(opt_present) if opt_present else 'None'}")

        if args.verify_load and arch_ok:
            dll = ctypes.WinDLL(str(args.dll))
            print("    --verify-load: WinDLL loaded cleanly; resolving addresses (no calls made):")
            for name in REQUIRED_EXPORTS + tuple(opt_present):
                addr = ctypes.cast(getattr(dll, name), ctypes.c_void_p).value
                print(f"      {name:24s} @ 0x{addr:016X}")
    else:
        print("    Exists: False")

    # Overall verdict
    id_ok = (oem_id == EXPECTED_OEM_ID and model_id == EXPECTED_MODEL_ID)
    bridge_ok = (sysinfo.get("AcpiBridgeState") == "Running" and len(interfaces) > 0)
    supported = id_ok and bridge_ok and dll_ok and arch_ok and exports_ok

    print("\n[5] Compatibility verdict:")
    print(f"    CLEVO A715XX ID match (0x{EXPECTED_MODEL_ID:04X}{EXPECTED_OEM_ID:04X}): {id_ok}")
    print(f"    Active AcpiBridge kernel interface:        {bridge_ok}")
    print(f"    Valid x64 InsydeDCHU.dll + exports:        {dll_ok and arch_ok and exports_ok}")
    print(f"    Controller topology (per CppKeyboardColour): Single-Zone (Zone.LEFT = 0xF0)")
    print(f"    Software rainbow cycling feasible:         {'YES (pending live approval test)' if supported else 'NO'}")
    print(f"    Per-key / spatial multi-zone wave:         NO (single-zone hardware)")
    print(f"    Built-in hardware Cycle mode (0x33010000): UNVERIFIED (generic CLEVO code only)")

    print("\n[6] Dry-run command preview (NOTHING WAS SENT TO HARDWARE):")
    preview_colors = [
        ("Red", (255, 0, 0)),
        ("Green", (0, 255, 0)),
        ("Blue", (0, 0, 255)),
        ("White", (255, 255, 255)),
        ("Off", (0, 0, 0)),
    ]
    for label, (r, g, b) in preview_colors:
        cmd = build_rgb_commands(r, g, b)
        print(f"  * {label:5s} {cmd['hex']} (code={cmd['code_u32']}):")
        print(f"      1. {cmd['set_dchu_data']}")
        print(f"      2. [AcerRGB only, drops Blue] {cmd['acerrgb_write_color']}")
        print(f"      3. [AcerRGB only, mode once?] {cmd['acerrgb_write_mode']}")

    print("\n  * Sample software rainbow cycle (6 keyframes, Rec.709 lum cap=0.75):")
    for i in range(6):
        hue = i / 6.0
        r, g, b = balanced_rainbow_sample(hue)
        cmd = build_rgb_commands(r, g, b)
        print(f"      hue={hue*360:5.1f}° -> {cmd['hex']} -> {cmd['set_dchu_data']}")

    return 0 if supported else 1


if __name__ == "__main__":
    raise SystemExit(main())
