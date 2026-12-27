"""Zero-dependency Windows system tray (Notification Area) helper via ctypes.

Uses native Win32 Shell_NotifyIconW + a hidden message window on a dedicated
daemon thread so the RGB animation continues seamlessly when the Tkinter GUI
is closed to the tray ("hidden icons" menu in the Windows 11 taskbar).
"""

from __future__ import annotations

import colorsys
import ctypes
from ctypes import wintypes
import math
import threading
from typing import Callable

# Win32 constants
WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

WM_TRAYICON = WM_USER + 100
WM_SHOW_EXISTING = WM_USER + 101

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIM_SETVERSION = 0x00000004

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001
NOTIFYICON_VERSION_4 = 4

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100
TPM_BOTTOMALIGN = 0x0020

IDI_APPLICATION = 32512
WS_POPUP = 0x80000000
BI_RGB = 0
DIB_RGB_COLORS = 0

ID_MENU_OPEN = 1001
ID_MENU_START = 1002
ID_MENU_STOP = 1003
ID_MENU_EXIT = 1004

TRAY_WINDOW_CLASS = "AcerA715RGB_TrayHost_Class"
TRAY_WINDOW_TITLE = "AcerA715RGB_TrayHost"

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, ctypes.c_void_p, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", ctypes.c_void_p),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", ctypes.c_void_p),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", ctypes.c_void_p),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", ctypes.c_void_p),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", ctypes.c_void_p),
        ("hbmColor", ctypes.c_void_p),
    ]


def _setup_win32_apis():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = ctypes.c_void_p
    user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.DefWindowProcW.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.PostMessageW.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT

    user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.LoadIconW.restype = ctypes.c_void_p
    user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
    user32.CreateIconIndirect.restype = ctypes.c_void_p
    user32.DestroyIcon.argtypes = [ctypes.c_void_p]
    user32.DestroyIcon.restype = wintypes.BOOL

    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = ctypes.c_void_p
    user32.AppendMenuW.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.c_size_t,
        wintypes.LPCWSTR,
    ]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.SetMenuDefaultItem.argtypes = [ctypes.c_void_p, wintypes.UINT, wintypes.UINT]
    user32.SetMenuDefaultItem.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [ctypes.c_void_p]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    gdi32.CreateDIBSection.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(BITMAPINFOHEADER),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = ctypes.c_void_p
    gdi32.CreateBitmap.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
    ]
    gdi32.CreateBitmap.restype = ctypes.c_void_p
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteObject.restype = wintypes.BOOL

    return user32, shell32, kernel32, gdi32


def create_rainbow_hicon(user32, gdi32, size: int = 32) -> tuple[int | None, bool]:
    """Build a crisp 32x32 ARGB rainbow ring HICON without Pillow."""
    bih = BITMAPINFOHEADER()
    bih.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bih.biWidth = size
    bih.biHeight = -size  # Top-down DIB
    bih.biPlanes = 1
    bih.biBitCount = 32
    bih.biCompression = BI_RGB

    bits_ptr = ctypes.c_void_p()
    hbm_color = gdi32.CreateDIBSection(
        None, ctypes.byref(bih), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0
    )
    if not hbm_color or not bits_ptr.value:
        return user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION)), False

    # Paint a smooth rainbow ring with dark center (reads clearly on dark & light taskbars).
    pixels = (ctypes.c_uint32 * (size * size)).from_address(bits_ptr.value)
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    outer_r = size * 0.46
    inner_r = size * 0.19

    for y in range(size):
        for x in range(size):
            dx = x - cx
            dy = y - cy
            dist = math.hypot(dx, dy)
            if dist <= outer_r:
                # Smooth 1px anti-aliased edge
                alpha_f = max(0.0, min(1.0, (outer_r - dist) + 0.6))
                if dist < inner_r:
                    r, g, b = 22, 26, 36
                else:
                    angle = (math.atan2(dy, dx) + math.pi) / (2.0 * math.pi)
                    rf, gf, bf = colorsys.hsv_to_rgb(angle, 0.95, 1.0)
                    r = int(round(rf * 255))
                    g = int(round(gf * 255))
                    b = int(round(bf * 255))
                a = int(round(alpha_f * 255))
                # Premultiplied BGRA
                pr = (r * a) // 255
                pg = (g * a) // 255
                pb = (b * a) // 255
                pixels[y * size + x] = (a << 24) | (pr << 16) | (pg << 8) | pb
            else:
                pixels[y * size + x] = 0

    mask_bytes = (ctypes.c_ubyte * (((size + 7) // 8) * size))()
    hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, mask_bytes)

    info = ICONINFO()
    info.fIcon = True
    info.xHotspot = 0
    info.yHotspot = 0
    info.hbmMask = hbm_mask
    info.hbmColor = hbm_color

    hicon = user32.CreateIconIndirect(ctypes.byref(info))
    gdi32.DeleteObject(hbm_color)
    if hbm_mask:
        gdi32.DeleteObject(hbm_mask)

    if not hicon:
        return user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION)), False
    return hicon, True


class SystemTray:
    """Runs a native Windows Notification Area icon on a daemon thread."""

    def __init__(
        self,
        tooltip: str,
        on_open: Callable[[], None],
        on_start: Callable[[], None],
        on_stop: Callable[[], None],
        on_exit: Callable[[], None],
    ) -> None:
        self._tooltip = tooltip[:127]
        self._on_open = on_open
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_exit = on_exit

        self._user32, self._shell32, self._kernel32, self._gdi32 = _setup_win32_apis()
        self._hwnd: int | None = None
        self._hicon: int | None = None
        self._owns_icon = False
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._started_ok = False
        self._icon_added = False
        self._wm_taskbar_created = self._user32.RegisterWindowMessageW("TaskbarCreated")
        self._wndproc_ref: WNDPROC | None = None
        self._hinstance = self._kernel32.GetModuleHandleW(None)
        self._class_name = TRAY_WINDOW_CLASS

    def start(self, timeout: float = 2.0) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self._started_ok
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="SystemTrayThread", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=timeout)
        return self._started_ok

    def notify(self, title: str, message: str) -> None:
        """Show a subtle Windows tray notification balloon/toast."""
        if not self._hwnd or not self._icon_added:
            return
        nid = self._make_nid()
        nid.uFlags = NIF_INFO
        nid.szInfoTitle = title[:63]
        nid.szInfo = message[:255]
        nid.dwInfoFlags = NIIF_INFO
        self._shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def set_tooltip(self, tooltip: str) -> None:
        self._tooltip = tooltip[:127]
        if not self._hwnd or not self._icon_added:
            return
        nid = self._make_nid()
        nid.uFlags = NIF_TIP
        nid.szTip = self._tooltip
        self._shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def stop(self) -> None:
        hwnd = self._hwnd
        if hwnd:
            self._user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None

    def _make_nid(self) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        return nid

    def _add_icon(self) -> bool:
        if not self._hwnd:
            return False
        nid = self._make_nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._hicon
        nid.szTip = self._tooltip
        ok = bool(self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        self._icon_added = ok
        return ok

    def _remove_icon(self) -> None:
        if self._hwnd and self._icon_added:
            nid = self._make_nid()
            self._shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            self._icon_added = False

    def _show_menu(self) -> None:
        if not self._hwnd:
            return
        menu = self._user32.CreatePopupMenu()
        if not menu:
            return
        try:
            self._user32.AppendMenuW(menu, MF_STRING, ID_MENU_OPEN, "Open Controller")
            self._user32.SetMenuDefaultItem(menu, ID_MENU_OPEN, 0)
            self._user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            self._user32.AppendMenuW(menu, MF_STRING, ID_MENU_START, "Start Lighting")
            self._user32.AppendMenuW(menu, MF_STRING, ID_MENU_STOP, "Stop Lighting")
            self._user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            self._user32.AppendMenuW(menu, MF_STRING, ID_MENU_EXIT, "Exit (Stop && Quit)")

            pt = wintypes.POINT()
            self._user32.GetCursorPos(ctypes.byref(pt))
            self._user32.SetForegroundWindow(self._hwnd)
            cmd = int(
                self._user32.TrackPopupMenu(
                    menu,
                    TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_NONOTIFY | TPM_RETURNCMD,
                    pt.x,
                    pt.y,
                    0,
                    self._hwnd,
                    None,
                )
            )
            self._user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        finally:
            self._user32.DestroyMenu(menu)

        if cmd == ID_MENU_OPEN:
            self._on_open()
        elif cmd == ID_MENU_START:
            self._on_start()
        elif cmd == ID_MENU_STOP:
            self._on_stop()
        elif cmd == ID_MENU_EXIT:
            self._on_exit()

    def _run(self) -> None:
        @WNDPROC
        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAYICON:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._on_open()
                    return 0
                if event == WM_RBUTTONUP:
                    self._show_menu()
                    return 0
            elif msg == WM_SHOW_EXISTING:
                self._on_open()
                return 0
            elif msg == self._wm_taskbar_created and self._wm_taskbar_created != 0:
                self._add_icon()
                return 0
            elif msg == WM_CLOSE:
                self._remove_icon()
                self._user32.DestroyWindow(hwnd)
                return 0
            elif msg == WM_DESTROY:
                self._remove_icon()
                self._user32.PostQuitMessage(0)
                return 0
            return self._user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = wndproc
        self._hicon, self._owns_icon = create_rainbow_hicon(self._user32, self._gdi32, size=32)

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = wndproc
        wc.hInstance = self._hinstance
        wc.lpszClassName = self._class_name
        wc.hIcon = self._hicon
        wc.hIconSm = self._hicon
        atom = self._user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = self._user32.CreateWindowExW(
            0,
            self._class_name,
            TRAY_WINDOW_TITLE,
            WS_POPUP,
            0,
            0,
            0,
            0,
            None,
            None,
            self._hinstance,
            None,
        )
        self._hwnd = hwnd
        self._started_ok = bool(hwnd) and self._add_icon()
        self._ready.set()

        if self._started_ok:
            msg = wintypes.MSG()
            while self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self._user32.TranslateMessage(ctypes.byref(msg))
                self._user32.DispatchMessageW(ctypes.byref(msg))

        self._remove_icon()
        self._hwnd = None
        if self._owns_icon and self._hicon:
            self._user32.DestroyIcon(self._hicon)
        self._hicon = None
        if atom:
            self._user32.UnregisterClassW(self._class_name, self._hinstance)


def signal_existing_tray_window() -> bool:
    """Ask an already-running instance (even if hidden in tray) to show its GUI."""
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.PostMessageW.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL
    hwnd = user32.FindWindowW(TRAY_WINDOW_CLASS, TRAY_WINDOW_TITLE)
    if hwnd:
        return bool(user32.PostMessageW(hwnd, WM_SHOW_EXISTING, 0, 0))
    return False
