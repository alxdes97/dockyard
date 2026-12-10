"""All Win32 calls used by Dockyard.

Every function checks the result of the underlying API call and logs failures.
Functions that change window state raise :class:`Win32Error` on failure so the
caller can roll back; read-only helpers return a neutral value instead.
"""

from __future__ import annotations

import ctypes
import fnmatch
import logging
import os
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

import psutil
import pywintypes
import win32api
import win32gui

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

LONG_PTR = ctypes.c_ssize_t
HRESULT = ctypes.c_long

# --------------------------------------------------------------------------- constants

GWL_STYLE = -16
GWL_EXSTYLE = -20
GWLP_HWNDPARENT = -8
GCLP_HICON = -14
GCLP_HICONSM = -34

WS_CHILD = 0x40000000
WS_POPUP = 0x80000000
WS_MINIMIZE = 0x20000000
WS_MAXIMIZE = 0x01000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_DLGMODALFRAME = 0x00000001
WS_EX_WINDOWEDGE = 0x00000100
WS_EX_CLIENTEDGE = 0x00000200
WS_EX_STATICEDGE = 0x00020000

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SWP_HIDEWINDOW = 0x0080
SWP_NOOWNERZORDER = 0x0200
SWP_ASYNCWINDOWPOS = 0x4000

SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOWMINIMIZED = 2
SW_SHOWMAXIMIZED = 3
SW_SHOWNOACTIVATE = 4
SW_SHOW = 5
SW_MINIMIZE = 6
SW_SHOWNA = 8
SW_RESTORE = 9

HWND_TOP = 0
HWND_BOTTOM = 1

WM_NULL = 0x0000
WM_GETICON = 0x007F
WM_NCACTIVATE = 0x0086
WM_CLOSE = 0x0010
WM_NCHITTEST = 0x0084
HTMINBUTTON = 8
HTMAXBUTTON = 9
HTCLOSE = 20
VK_MENU = 0x12
VK_F4 = 0x73
ICON_SMALL = 0
ICON_BIG = 1
ICON_SMALL2 = 2
SMTO_BLOCK = 0x0001
SMTO_ABORTIFHUNG = 0x0002

GW_OWNER = 4
GW_HWNDNEXT = 2
GA_PARENT = 1

ERROR_ACCESS_DENIED = 5
ERROR_INVALID_WINDOW_HANDLE = 1400

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_CAPTION_COLOR = 35

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20  # TokenElevation

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
DPI_HOSTING_BEHAVIOR_MIXED = 1

UWP_FRAME_CLASS = "ApplicationFrameWindow"
UWP_FRAME_PROCESS = "applicationframehost.exe"
UWP_CORE_CLASS = "Windows.UI.Core.CoreWindow"

# Shell / system windows that must never be offered for management.
SYSTEM_WINDOW_CLASSES = frozenset(
    {
        "Progman",
        "WorkerW",
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "NotifyIconOverflowWindow",
        "TopLevelWindowForOverflowXamlIsland",
        "XamlExplorerHostIslandWindow",
        "Windows.UI.Core.CoreWindow",
        "ForegroundStaging",
        "MultitaskingViewFrame",
        "EdgeUiInputTopWndClass",
        "Shell_InputSwitchTopLevelWindow",
        "ThumbnailDeviceHelperWnd",
        "PseudoConsoleWindow",
        "IME",
        "MSCTFIME UI",
        "Windows.Internal.Shell.TabProxyWindow",
    }
)

# --------------------------------------------------------------------------- structs


class RECT(ctypes.Structure):
    """Win32 RECT."""

    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    def as_tuple(self) -> tuple[int, int, int, int]:
        """Return (left, top, right, bottom)."""
        return (self.left, self.top, self.right, self.bottom)


class WINDOWPLACEMENT(ctypes.Structure):
    """Win32 WINDOWPLACEMENT."""

    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", RECT),
    ]


class ICONINFO(ctypes.Structure):
    """Win32 ICONINFO."""

    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAP(ctypes.Structure):
    """Win32 BITMAP."""

    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", wintypes.LPVOID),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    """Win32 BITMAPINFOHEADER (used with an empty colour table for 32bpp DIBs)."""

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


class DWM_THUMBNAIL_PROPERTIES(ctypes.Structure):
    """Win32 DWM_THUMBNAIL_PROPERTIES."""

    _fields_ = [
        ("dwFlags", wintypes.DWORD),
        ("rcDestination", RECT),
        ("rcSource", RECT),
        ("opacity", ctypes.c_ubyte),
        ("fVisible", wintypes.BOOL),
        ("fSourceClientAreaOnly", wintypes.BOOL),
    ]


DWM_TNP_RECTDESTINATION = 0x1
DWM_TNP_OPACITY = 0x4
DWM_TNP_VISIBLE = 0x8
DWM_TNP_SOURCECLIENTAREAONLY = 0x10

WINEVENTPROC = ctypes.WINFUNCTYPE(
    None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD
)

# --------------------------------------------------------------------------- prototypes


def _proto(dll: ctypes.WinDLL, name: str, restype: object, *argtypes: object) -> Optional[Callable]:
    """Declare a foreign function's signature; return None if the export is missing."""
    try:
        func = getattr(dll, name)
    except AttributeError:
        log.debug("Export %s is not available on this Windows version", name)
        return None
    func.restype = restype
    func.argtypes = list(argtypes)
    return func


HWND = wintypes.HWND
_GetWindowLongPtrW = _proto(user32, "GetWindowLongPtrW", LONG_PTR, HWND, ctypes.c_int)
_SetWindowLongPtrW = _proto(user32, "SetWindowLongPtrW", LONG_PTR, HWND, ctypes.c_int, LONG_PTR)
_GetClassLongPtrW = _proto(user32, "GetClassLongPtrW", ctypes.c_size_t, HWND, ctypes.c_int)
_SetWindowPos = _proto(user32, "SetWindowPos", wintypes.BOOL, HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT)
_ShowWindow = _proto(user32, "ShowWindow", wintypes.BOOL, HWND, ctypes.c_int)
_ShowWindowAsync = _proto(user32, "ShowWindowAsync", wintypes.BOOL, HWND, ctypes.c_int)
_IsWindow = _proto(user32, "IsWindow", wintypes.BOOL, HWND)
_IsWindowVisible = _proto(user32, "IsWindowVisible", wintypes.BOOL, HWND)
_IsIconic = _proto(user32, "IsIconic", wintypes.BOOL, HWND)
_IsZoomed = _proto(user32, "IsZoomed", wintypes.BOOL, HWND)
_IsHungAppWindow = _proto(user32, "IsHungAppWindow", wintypes.BOOL, HWND)
_GetWindowRect = _proto(user32, "GetWindowRect", wintypes.BOOL, HWND, ctypes.POINTER(RECT))
_GetClientRect = _proto(user32, "GetClientRect", wintypes.BOOL, HWND, ctypes.POINTER(RECT))
_GetWindowPlacement = _proto(user32, "GetWindowPlacement", wintypes.BOOL, HWND, ctypes.POINTER(WINDOWPLACEMENT))
_SetWindowPlacement = _proto(user32, "SetWindowPlacement", wintypes.BOOL, HWND, ctypes.POINTER(WINDOWPLACEMENT))
_SetParent = _proto(user32, "SetParent", HWND, HWND, HWND)
_GetAncestor = _proto(user32, "GetAncestor", HWND, HWND, wintypes.UINT)
_GetWindow = _proto(user32, "GetWindow", HWND, HWND, wintypes.UINT)
_GetTopWindow = _proto(user32, "GetTopWindow", HWND, HWND)
_GetForegroundWindow = _proto(user32, "GetForegroundWindow", HWND)
_GetShellWindow = _proto(user32, "GetShellWindow", HWND)
_SetForegroundWindow = _proto(user32, "SetForegroundWindow", wintypes.BOOL, HWND)
_BringWindowToTop = _proto(user32, "BringWindowToTop", wintypes.BOOL, HWND)
_SetFocus = _proto(user32, "SetFocus", HWND, HWND)
_SwitchToThisWindow = _proto(user32, "SwitchToThisWindow", None, HWND, wintypes.BOOL)
_GetWindowThreadProcessId = _proto(user32, "GetWindowThreadProcessId", wintypes.DWORD, HWND, ctypes.POINTER(wintypes.DWORD))
_AttachThreadInput = _proto(user32, "AttachThreadInput", wintypes.BOOL, wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
_SendMessageTimeoutW = _proto(
    user32, "SendMessageTimeoutW", LONG_PTR, HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
)
_SendMessageW = _proto(user32, "SendMessageW", LONG_PTR, HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_PostMessageW = _proto(user32, "PostMessageW", wintypes.BOOL, HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_SetWindowRgn = _proto(user32, "SetWindowRgn", ctypes.c_int, HWND, wintypes.HRGN, wintypes.BOOL)
_GetIconInfo = _proto(user32, "GetIconInfo", wintypes.BOOL, wintypes.HICON, ctypes.POINTER(ICONINFO))
_DestroyIcon = _proto(user32, "DestroyIcon", wintypes.BOOL, wintypes.HICON)
_GetDpiForWindow = _proto(user32, "GetDpiForWindow", wintypes.UINT, HWND)
_GetCursorPos = _proto(user32, "GetCursorPos", wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
_GetAsyncKeyState = _proto(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
_SetProcessDpiAwarenessContext = _proto(user32, "SetProcessDpiAwarenessContext", wintypes.BOOL, wintypes.HANDLE)
_GetThreadDpiAwarenessContext = _proto(user32, "GetThreadDpiAwarenessContext", wintypes.HANDLE)
_AreDpiAwarenessContextsEqual = _proto(user32, "AreDpiAwarenessContextsEqual", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
_SetThreadDpiHostingBehavior = _proto(user32, "SetThreadDpiHostingBehavior", ctypes.c_int, ctypes.c_int)
_SetWinEventHook = _proto(
    user32, "SetWinEventHook", wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE,
    WINEVENTPROC, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
)
_UnhookWinEvent = _proto(user32, "UnhookWinEvent", wintypes.BOOL, wintypes.HANDLE)

_CreateRectRgn = _proto(gdi32, "CreateRectRgn", wintypes.HRGN, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
_DeleteObject = _proto(gdi32, "DeleteObject", wintypes.BOOL, wintypes.HGDIOBJ)
_GetObjectW = _proto(gdi32, "GetObjectW", ctypes.c_int, wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID)
_CreateCompatibleDC = _proto(gdi32, "CreateCompatibleDC", wintypes.HDC, wintypes.HDC)
_DeleteDC = _proto(gdi32, "DeleteDC", wintypes.BOOL, wintypes.HDC)
_GetDIBits = _proto(
    gdi32, "GetDIBits", ctypes.c_int, wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    wintypes.LPVOID, ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT,
)

_GetCurrentThreadId = _proto(kernel32, "GetCurrentThreadId", wintypes.DWORD)
_OpenProcess = _proto(kernel32, "OpenProcess", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_CloseHandle = _proto(kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
_GetCurrentProcess = _proto(kernel32, "GetCurrentProcess", wintypes.HANDLE)
_QueryFullProcessImageNameW = _proto(
    kernel32, "QueryFullProcessImageNameW", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
)
_OpenProcessToken = _proto(advapi32, "OpenProcessToken", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
_GetTokenInformation = _proto(
    advapi32, "GetTokenInformation", wintypes.BOOL, wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
)
_SHDefExtractIconW = _proto(
    shell32, "SHDefExtractIconW", HRESULT, wintypes.LPCWSTR, ctypes.c_int, wintypes.UINT,
    ctypes.POINTER(wintypes.HICON), ctypes.POINTER(wintypes.HICON), wintypes.UINT,
)
_ShellExecuteW = _proto(
    shell32, "ShellExecuteW", wintypes.HINSTANCE, HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
    wintypes.LPCWSTR, ctypes.c_int,
)

_DwmGetWindowAttribute = _proto(dwmapi, "DwmGetWindowAttribute", HRESULT, HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD)
_DwmSetWindowAttribute = _proto(dwmapi, "DwmSetWindowAttribute", HRESULT, HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD)
_DwmRegisterThumbnail = _proto(dwmapi, "DwmRegisterThumbnail", HRESULT, HWND, HWND, ctypes.POINTER(wintypes.HANDLE))
_DwmUnregisterThumbnail = _proto(dwmapi, "DwmUnregisterThumbnail", HRESULT, wintypes.HANDLE)
_DwmUpdateThumbnailProperties = _proto(
    dwmapi, "DwmUpdateThumbnailProperties", HRESULT, wintypes.HANDLE, ctypes.POINTER(DWM_THUMBNAIL_PROPERTIES)
)
_DwmQueryThumbnailSourceSize = _proto(dwmapi, "DwmQueryThumbnailSourceSize", HRESULT, wintypes.HANDLE, ctypes.POINTER(wintypes.SIZE))

# --------------------------------------------------------------------------- errors


class Win32Error(Exception):
    """A Win32 API call failed; ``code`` is the GetLastError()/HRESULT value."""

    def __init__(self, func: str, code: int, hwnd: int = 0) -> None:
        self.func = func
        self.code = code
        self.hwnd = hwnd
        super().__init__(f"{func} failed for hwnd={hwnd:#x}: [{code}] {format_error(code)}")

    @property
    def access_denied(self) -> bool:
        """True if the failure was ERROR_ACCESS_DENIED (typically UIPI / elevated target)."""
        return self.code == ERROR_ACCESS_DENIED or self.code == -2147024891  # E_ACCESSDENIED

    @property
    def window_gone(self) -> bool:
        """True if the window handle is no longer valid."""
        return self.code == ERROR_INVALID_WINDOW_HANDLE


def format_error(code: int) -> str:
    """Return the system message for an error code."""
    try:
        return win32api.FormatMessage(code & 0xFFFFFFFF).strip()
    except pywintypes.error:
        return "unknown error"


def _raise(func: str, hwnd: int = 0, code: Optional[int] = None, quiet: bool = False) -> None:
    """Log and raise a Win32Error using the thread's last error unless ``code`` is given.

    ``quiet`` logs at DEBUG level for failures the caller expects and handles.
    """
    err = Win32Error(func, ctypes.get_last_error() if code is None else code, hwnd)
    log.log(logging.DEBUG if quiet else logging.ERROR, "%s", err)
    raise err


def _warn(func: str, hwnd: int = 0, code: Optional[int] = None) -> None:
    """Log a non-fatal Win32 failure."""
    code = ctypes.get_last_error() if code is None else code
    log.warning("%s failed for hwnd=%#x: [%s] %s", func, hwnd, code, format_error(code))


def _h(value: Optional[int]) -> int:
    """Normalise a ctypes handle result (None for NULL) to an int."""
    return int(value or 0)


# --------------------------------------------------------------------------- DPI


def enable_per_monitor_dpi_awareness() -> str:
    """Make the process Per-Monitor DPI Aware V2 (must run before any window exists).

    Returns a short description of the awareness that ended up active.
    """
    if _SetProcessDpiAwarenessContext is not None:
        ctypes.set_last_error(0)
        if _SetProcessDpiAwarenessContext(wintypes.HANDLE(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)):
            log.info("DPI awareness set to Per-Monitor V2")
            return "per-monitor-v2"
        code = ctypes.get_last_error()
        if code == ERROR_ACCESS_DENIED and is_per_monitor_v2():
            log.info("DPI awareness was already Per-Monitor V2")
            return "per-monitor-v2"
        _warn("SetProcessDpiAwarenessContext", code=code)
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        log.info("DPI awareness set to Per-Monitor (V1 fallback)")
        return "per-monitor-v1"
    except OSError as exc:
        log.error("Could not set DPI awareness: %s", exc)
        return "unknown"


def is_per_monitor_v2() -> bool:
    """Return True if the calling thread runs with Per-Monitor V2 DPI awareness."""
    if _GetThreadDpiAwarenessContext is None or _AreDpiAwarenessContextsEqual is None:
        return False
    ctx = _GetThreadDpiAwarenessContext()
    return bool(_AreDpiAwarenessContextsEqual(ctx, wintypes.HANDLE(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)))


def allow_mixed_dpi_hosting() -> None:
    """Let windows created on this thread host child windows with another DPI awareness (embed mode)."""
    if _SetThreadDpiHostingBehavior is None:
        return
    previous = _SetThreadDpiHostingBehavior(DPI_HOSTING_BEHAVIOR_MIXED)
    if previous < 0:
        _warn("SetThreadDpiHostingBehavior")
    else:
        log.debug("DPI hosting behavior set to mixed")


def set_app_user_model_id(app_id: str) -> None:
    """Give the process its own taskbar identity (otherwise it is grouped under python.exe)."""
    hr = shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id))
    if hr != 0:
        log.warning("SetCurrentProcessExplicitAppUserModelID failed: hr=%#x", hr & 0xFFFFFFFF)


def get_window_dpi(hwnd: int) -> int:
    """Return the DPI of the monitor the window is on (96 = 100 %)."""
    if _GetDpiForWindow is None:
        return 96
    dpi = _GetDpiForWindow(hwnd)
    if not dpi:
        _warn("GetDpiForWindow", hwnd)
        return 96
    return int(dpi)


# --------------------------------------------------------------------------- basic queries


def is_window(hwnd: int) -> bool:
    """Return True if ``hwnd`` identifies an existing window."""
    return bool(hwnd) and bool(_IsWindow(hwnd))


def is_visible(hwnd: int) -> bool:
    """Return True if the window has WS_VISIBLE (and all its ancestors are visible)."""
    return bool(_IsWindowVisible(hwnd))


def is_minimized(hwnd: int) -> bool:
    """Return True if the window is minimized."""
    return bool(_IsIconic(hwnd))


def is_maximized(hwnd: int) -> bool:
    """Return True if the window is maximized."""
    return bool(_IsZoomed(hwnd))


def is_hung(hwnd: int) -> bool:
    """Return True if Windows considers the window's thread not responding."""
    return bool(_IsHungAppWindow(hwnd))


def is_responsive(hwnd: int, timeout_ms: int = 200) -> bool:
    """Return True if the window's thread answers WM_NULL within ``timeout_ms``.

    Used before synchronous cross-process calls so a hung app cannot freeze the UI.
    """
    if is_hung(hwnd):
        return False
    result = ctypes.c_size_t()
    ok = _SendMessageTimeoutW(hwnd, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result))
    if not ok:
        _warn("SendMessageTimeout(WM_NULL)", hwnd)
    return bool(ok)


def get_window_text(hwnd: int) -> str:
    """Return the window title (does not send messages, so it is safe for hung windows)."""
    try:
        return win32gui.GetWindowText(hwnd)
    except pywintypes.error as exc:
        log.debug("GetWindowText failed for %#x: %s", hwnd, exc)
        return ""


def get_class_name(hwnd: int) -> str:
    """Return the window class name."""
    try:
        return win32gui.GetClassName(hwnd)
    except pywintypes.error as exc:
        log.debug("GetClassName failed for %#x: %s", hwnd, exc)
        return ""


def get_thread_and_pid(hwnd: int) -> tuple[int, int]:
    """Return (thread id, process id) that own the window, or (0, 0) on failure."""
    pid = wintypes.DWORD()
    tid = _GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not tid:
        _warn("GetWindowThreadProcessId", hwnd)
        return 0, 0
    return int(tid), int(pid.value)


def get_pid(hwnd: int) -> int:
    """Return the process id that owns the window."""
    return get_thread_and_pid(hwnd)[1]


def get_process_info(pid: int) -> tuple[str, str]:
    """Return (process name, exe path) for a PID; empty strings if unknown."""
    try:
        proc = psutil.Process(pid)
        name = proc.name()
        try:
            exe = proc.exe()
        except (psutil.AccessDenied, psutil.ZombieProcess):
            exe = _query_image_name(pid)
        return name, exe
    except psutil.NoSuchProcess:
        return "", ""
    except psutil.AccessDenied:
        exe = _query_image_name(pid)
        return (os.path.basename(exe) if exe else ""), exe


def _query_image_name(pid: int) -> str:
    """Return the exe path via QueryFullProcessImageNameW (works for most elevated processes)."""
    handle = _OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        _warn("OpenProcess")
        return ""
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if not _QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            _warn("QueryFullProcessImageNameW")
            return ""
        return buf.value
    finally:
        _CloseHandle(handle)


def get_style(hwnd: int) -> int:
    """Return GWL_STYLE as an unsigned 32-bit value."""
    return _get_long(hwnd, GWL_STYLE) & 0xFFFFFFFF


def get_exstyle(hwnd: int) -> int:
    """Return GWL_EXSTYLE as an unsigned 32-bit value."""
    return _get_long(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF


def get_owner(hwnd: int) -> int:
    """Return the owner window (GW_OWNER), 0 if none."""
    return _h(_GetWindow(hwnd, GW_OWNER))


def get_parent(hwnd: int) -> int:
    """Return the real parent window (GetAncestor GA_PARENT); the desktop for top-level windows."""
    return _h(_GetAncestor(hwnd, GA_PARENT))


def get_desktop_window() -> int:
    """Return the desktop window handle."""
    return int(win32gui.GetDesktopWindow())


def get_shell_window() -> int:
    """Return the shell's desktop window (Progman) handle."""
    return _h(_GetShellWindow())


def _get_long(hwnd: int, index: int) -> int:
    """GetWindowLongPtrW with error checking (0 is a legal value, so last error is checked)."""
    ctypes.set_last_error(0)
    value = _GetWindowLongPtrW(hwnd, index)
    if value == 0 and ctypes.get_last_error():
        _raise(f"GetWindowLongPtr({index})", hwnd)
    return int(value)


def _set_long(hwnd: int, index: int, value: int, quiet: bool = False) -> int:
    """SetWindowLongPtrW with error checking; returns the previous value."""
    if index in (GWL_STYLE, GWL_EXSTYLE) and value & 0x80000000:
        value -= 1 << 32  # pass 32-bit styles as a signed LONG so the high bit survives
    ctypes.set_last_error(0)
    previous = _SetWindowLongPtrW(hwnd, index, value)
    if previous == 0 and ctypes.get_last_error():
        _raise(f"SetWindowLongPtr({index})", hwnd, quiet=quiet)
    return int(previous)


def _set_style_checked(hwnd: int, index: int, value: int, name: str) -> None:
    """Set a style long and verify it changed (UIPI can silently block writes to elevated windows)."""
    previous = _set_long(hwnd, index, value) & 0xFFFFFFFF
    actual = _get_long(hwnd, index) & 0xFFFFFFFF
    if actual != value:
        if actual == previous and previous != value:
            _raise(f"SetWindowLongPtr({name}) verification", hwnd, code=ERROR_ACCESS_DENIED)
        log.debug("hwnd %#x adjusted %s: requested %#010x, got %#010x", hwnd, name, value, actual)
    log.debug("hwnd %#x %s %#010x -> %#010x", hwnd, name, previous, actual)


def set_style(hwnd: int, style: int) -> None:
    """Set GWL_STYLE."""
    _set_style_checked(hwnd, GWL_STYLE, style, "GWL_STYLE")


def set_exstyle(hwnd: int, exstyle: int) -> None:
    """Set GWL_EXSTYLE."""
    _set_style_checked(hwnd, GWL_EXSTYLE, exstyle, "GWL_EXSTYLE")


def set_owner(hwnd: int, owner: int) -> None:
    """Set the owner of a top-level window via SetWindowLongPtr(GWLP_HWNDPARENT).

    Success is decided by reading the owner back: after the previous owner was
    destroyed, Windows reports ERROR_INVALID_WINDOW_HANDLE even though the call works.
    """
    if get_owner(hwnd) == owner:
        return
    try:
        _set_long(hwnd, GWLP_HWNDPARENT, owner, quiet=True)
    except Win32Error as exc:
        if not is_window(hwnd) or get_owner(hwnd) != owner:
            log.warning("%s", exc)
            raise
        log.info("Ignoring spurious %s; owner of %#x is %#x as requested", exc.code, hwnd, owner)
    if get_owner(hwnd) != owner:
        _raise("SetWindowLongPtr(GWLP_HWNDPARENT) verification", hwnd, code=ERROR_ACCESS_DENIED)
    log.debug("hwnd %#x owner -> %#x", hwnd, owner)


def set_parent(hwnd: int, parent: int) -> int:
    """SetParent; returns the previous parent."""
    ctypes.set_last_error(0)
    previous = _SetParent(hwnd, parent or None)
    if not previous and ctypes.get_last_error():
        _raise("SetParent", hwnd)
    log.debug("hwnd %#x parent -> %#x", hwnd, parent)
    return _h(previous)


# --------------------------------------------------------------------------- geometry


def get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    """Return the window rect in physical screen pixels (left, top, right, bottom)."""
    rect = RECT()
    if not _GetWindowRect(hwnd, ctypes.byref(rect)):
        _raise("GetWindowRect", hwnd)
    return rect.as_tuple()


def get_client_rect(hwnd: int) -> tuple[int, int, int, int]:
    """Return the client rect (0, 0, width, height) in physical pixels."""
    rect = RECT()
    if not _GetClientRect(hwnd, ctypes.byref(rect)):
        _raise("GetClientRect", hwnd)
    return rect.as_tuple()


def get_extended_frame_bounds(hwnd: int) -> Optional[tuple[int, int, int, int]]:
    """Return the visible frame bounds from DWM (excludes invisible resize borders)."""
    rect = RECT()
    hr = _DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect))
    if hr != 0:
        log.debug("DwmGetWindowAttribute(EXTENDED_FRAME_BOUNDS) hr=%#x for %#x", hr & 0xFFFFFFFF, hwnd)
        return None
    return rect.as_tuple()


def set_dark_title_bar(hwnd: int, caption_rgb: Optional[tuple[int, int, int]] = None) -> bool:
    """Ask DWM for a dark title bar (Windows 10 20H1+); optionally tint it (Windows 11 only).

    Returns False if this Windows version does not support it; that is not an error.
    """
    on = wintypes.BOOL(1)
    ok = False
    for attribute in (DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD):
        if _DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(on), ctypes.sizeof(on)) == 0:
            ok = True
            break
    if caption_rgb is not None:
        r, g, b = caption_rgb
        color = wintypes.DWORD(r | (g << 8) | (b << 16))  # COLORREF is 0x00BBGGRR
        _DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, ctypes.byref(color), ctypes.sizeof(color))
    if not ok:
        log.debug("Dark title bar is not supported for %#x", hwnd)
    return ok


def get_frame_margins(hwnd: int) -> tuple[int, int, int, int]:
    """Return the invisible border sizes (left, top, right, bottom) between GetWindowRect and the visible frame."""
    try:
        wl, wt, wr, wb = get_window_rect(hwnd)
    except Win32Error:
        return (0, 0, 0, 0)
    bounds = get_extended_frame_bounds(hwnd)
    if bounds is None:
        return (0, 0, 0, 0)
    fl, ft, fr, fb = bounds
    margins = (fl - wl, ft - wt, wr - fr, wb - fb)
    if any(m < 0 or m > 64 for m in margins):  # nonsense while hidden/minimized
        return (0, 0, 0, 0)
    return margins


def get_placement(hwnd: int) -> dict:
    """Return GetWindowPlacement as a JSON-serialisable dict."""
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(wp)
    if not _GetWindowPlacement(hwnd, ctypes.byref(wp)):
        _raise("GetWindowPlacement", hwnd)
    return {
        "flags": wp.flags,
        "showCmd": wp.showCmd,
        "ptMin": [wp.ptMinPosition.x, wp.ptMinPosition.y],
        "ptMax": [wp.ptMaxPosition.x, wp.ptMaxPosition.y],
        "rcNormal": list(wp.rcNormalPosition.as_tuple()),
    }


def set_placement(hwnd: int, placement: dict) -> None:
    """Apply a dict produced by :func:`get_placement`."""
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(wp)
    wp.flags = int(placement.get("flags", 0))
    wp.showCmd = int(placement.get("showCmd", SW_SHOWNORMAL))
    wp.ptMinPosition = wintypes.POINT(*placement.get("ptMin", [-1, -1]))
    wp.ptMaxPosition = wintypes.POINT(*placement.get("ptMax", [-1, -1]))
    wp.rcNormalPosition = RECT(*placement.get("rcNormal", [0, 0, 640, 480]))
    if not _SetWindowPlacement(hwnd, ctypes.byref(wp)):
        _raise("SetWindowPlacement", hwnd)


def set_window_pos(
    hwnd: int, x: int, y: int, width: int, height: int, flags: int = 0, insert_after: int = HWND_TOP
) -> None:
    """SetWindowPos with error checking (coordinates are physical pixels)."""
    if not _SetWindowPos(hwnd, insert_after or None, int(x), int(y), int(width), int(height), flags):
        _raise("SetWindowPos", hwnd)


def apply_frame_change(hwnd: int) -> None:
    """Make Windows recalculate the non-client area after a style change (SWP_FRAMECHANGED)."""
    set_window_pos(hwnd, 0, 0, 0, 0, SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER)


def place_below(hwnd: int, above: int) -> None:
    """Put ``hwnd`` directly below ``above`` in the z-order without activating it."""
    set_window_pos(hwnd, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER, insert_after=above)


def set_clip_region(hwnd: int, width: Optional[int], height: Optional[int]) -> None:
    """Clip a window to (0, 0, width, height) in window coordinates; ``None`` removes the clip."""
    region = _CreateRectRgn(0, 0, int(width), int(height)) if width is not None and height is not None else None
    if width is not None and not region:
        _raise("CreateRectRgn", hwnd)
    if not _SetWindowRgn(hwnd, region, True):
        if region:
            _DeleteObject(region)  # the system owns it only on success
        _raise("SetWindowRgn", hwnd)


# --------------------------------------------------------------------------- show / focus


def show_window(hwnd: int, cmd: int, asynchronous: bool = False) -> bool:
    """ShowWindow / ShowWindowAsync; returns whether the window was previously visible.

    ShowWindow's return value is the previous visibility and its last error is
    unreliable, so a synchronous call is verified through the WS_VISIBLE bit.
    """
    name = "ShowWindowAsync" if asynchronous else "ShowWindow"
    ctypes.set_last_error(0)
    was_visible = bool((_ShowWindowAsync if asynchronous else _ShowWindow)(hwnd, cmd))
    code = ctypes.get_last_error()
    if not is_window(hwnd):
        _raise(name, hwnd, ERROR_INVALID_WINDOW_HANDLE)
    if not asynchronous:
        visible = bool(_get_long(hwnd, GWL_STYLE) & _WS_VISIBLE)
        if (cmd == SW_HIDE and visible) or (cmd in _SHOW_CMDS and not visible):
            _raise(f"{name}({cmd}) verification", hwnd, code or ERROR_ACCESS_DENIED)
    return was_visible


_WS_VISIBLE = 0x10000000
_SHOW_CMDS = frozenset({SW_SHOWNORMAL, SW_SHOWMINIMIZED, SW_SHOWMAXIMIZED, SW_SHOWNOACTIVATE, SW_SHOW, 7, SW_SHOWNA, SW_RESTORE})
_VK_UNASSIGNED = 0xE8
_KEYEVENTF_KEYUP = 0x0002


def get_foreground_window() -> int:
    """Return the current foreground window."""
    return _h(_GetForegroundWindow())


def bring_to_foreground(hwnd: int) -> bool:
    """Activate a window, working around the foreground lock with AttachThreadInput.

    Returns True if the window is the foreground window afterwards.
    """
    if is_minimized(hwnd):
        show_window(hwnd, SW_RESTORE)
    if _SetForegroundWindow(hwnd) and get_foreground_window() == hwnd:
        return True

    current_tid = _GetCurrentThreadId()
    fg = get_foreground_window()
    fg_tid = get_thread_and_pid(fg)[0] if fg else 0
    target_tid = get_thread_and_pid(hwnd)[0]
    attached: list[int] = []
    try:
        for tid in {fg_tid, target_tid}:
            if tid and tid != current_tid:
                if _AttachThreadInput(current_tid, tid, True):
                    attached.append(tid)
                else:
                    log.debug("AttachThreadInput to thread %s denied (%s)", tid, ctypes.get_last_error())
        _BringWindowToTop(hwnd)
        _SetForegroundWindow(hwnd)
        _SetFocus(hwnd)
    finally:
        for tid in attached:
            if not _AttachThreadInput(current_tid, tid, False):
                _warn("AttachThreadInput(detach)", hwnd)
    if get_foreground_window() != hwnd:
        # The process that sent the last input event may set the foreground window.
        # An unassigned virtual key gives us that right without side effects in other apps.
        win32api.keybd_event(_VK_UNASSIGNED, 0, 0, 0)
        win32api.keybd_event(_VK_UNASSIGNED, 0, _KEYEVENTF_KEYUP, 0)
        _SetForegroundWindow(hwnd)
    if get_foreground_window() != hwnd and _SwitchToThisWindow is not None:
        _SwitchToThisWindow(hwnd, True)
    ok = get_foreground_window() == hwnd
    if not ok:
        log.warning("Could not bring %#x to the foreground (foreground is %#x)", hwnd, get_foreground_window())
    return ok


def focus_child_window(hwnd: int) -> None:
    """Give keyboard focus to an embedded (WS_CHILD) window of another thread."""
    current_tid = _GetCurrentThreadId()
    target_tid = get_thread_and_pid(hwnd)[0]
    if not target_tid or target_tid == current_tid:
        _SetFocus(hwnd)
        return
    if not _AttachThreadInput(current_tid, target_tid, True):
        _warn("AttachThreadInput", hwnd)
        return
    try:
        _SetFocus(hwnd)
    finally:
        _AttachThreadInput(current_tid, target_tid, False)


def set_nc_active(hwnd: int, active: bool) -> None:
    """Repaint a window's title bar as active/inactive without changing activation."""
    _SendMessageW(hwnd, WM_NCACTIVATE, 1 if active else 0, 0)


def post_close(hwnd: int) -> None:
    """Ask a window to close (WM_CLOSE) without waiting."""
    if not _PostMessageW(hwnd, WM_CLOSE, 0, 0):
        _raise("PostMessage(WM_CLOSE)", hwnd)


def get_cursor_pos() -> Optional[tuple[int, int]]:
    """Return the cursor position in physical screen pixels, or None if it cannot be read (secure desktop)."""
    pt = wintypes.POINT()
    if not _GetCursorPos(ctypes.byref(pt)):
        _warn("GetCursorPos")
        return None
    return pt.x, pt.y


def is_key_down(vk: int) -> bool:
    """Return True if the virtual key is held down right now."""
    return bool(_GetAsyncKeyState(vk) & 0x8000)


def hit_test(hwnd: int, x: int, y: int, timeout_ms: int = 100) -> Optional[int]:
    """Ask a window which part of it is at screen point (x, y) (WM_NCHITTEST); None if it does not answer in time."""
    result = ctypes.c_size_t()
    lparam = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    if not _SendMessageTimeoutW(hwnd, WM_NCHITTEST, 0, lparam, SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result)):
        log.debug("WM_NCHITTEST to %#x got no answer (%s)", hwnd, ctypes.get_last_error())  # often a closing window
        return None
    return ctypes.c_ssize_t(result.value).value


# --------------------------------------------------------------------------- taskbar / enumeration


def is_cloaked(hwnd: int) -> bool:
    """Return True if DWM cloaks the window (other virtual desktop, suspended UWP, etc.)."""
    cloaked = wintypes.DWORD()
    hr = _DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return hr == 0 and cloaked.value != 0


def is_taskbar_window(hwnd: int) -> bool:
    """Heuristic used by the taskbar: visible, not cloaked, and either APPWINDOW or (unowned and not TOOLWINDOW)."""
    if not is_window(hwnd) or not is_visible(hwnd) or is_cloaked(hwnd):
        return False
    try:
        exstyle = get_exstyle(hwnd)
    except Win32Error:
        return False
    if exstyle & WS_EX_APPWINDOW:
        return True
    return not (exstyle & WS_EX_TOOLWINDOW) and get_owner(hwnd) == 0


@dataclass
class WindowInfo:
    """Description of a top-level window that could be managed."""

    hwnd: int
    title: str
    class_name: str
    pid: int
    process_name: str
    exe_path: str
    is_uwp: bool = False
    elevated: Optional[bool] = None
    extra: dict = field(default_factory=dict)

    @property
    def display_process(self) -> str:
        """Process name for display, with a UWP hint."""
        return f"{self.process_name} (UWP)" if self.is_uwp else self.process_name


def enum_top_level_windows() -> list[int]:
    """Return all top-level window handles in z-order (topmost first)."""
    handles: list[int] = []

    def _cb(hwnd: int, _: object) -> bool:
        handles.append(hwnd)
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except pywintypes.error as exc:
        log.error("EnumWindows failed: %s", exc)
    return handles


def is_candidate_window(hwnd: int, exclude_pids: Iterable[int] = ()) -> bool:
    """Return True if a window looks like a normal app window the user could add."""
    if not is_visible(hwnd) or is_cloaked(hwnd):
        return False
    if hwnd in (get_desktop_window(), get_shell_window()):
        return False
    if not get_window_text(hwnd).strip():
        return False
    if get_class_name(hwnd) in SYSTEM_WINDOW_CLASSES:
        return False
    try:
        style = get_style(hwnd)
        exstyle = get_exstyle(hwnd)
    except Win32Error:
        return False
    if style & WS_CHILD:
        return False
    if exstyle & WS_EX_TOOLWINDOW and not exstyle & WS_EX_APPWINDOW:
        return False
    if exstyle & WS_EX_NOACTIVATE:
        return False
    if get_owner(hwnd) and not exstyle & WS_EX_APPWINDOW:
        return False
    if get_pid(hwnd) in set(exclude_pids):
        return False
    return True


def describe_window(hwnd: int) -> WindowInfo:
    """Collect title, class, process and UWP/elevation information for a window."""
    _, pid = get_thread_and_pid(hwnd)
    class_name = get_class_name(hwnd)
    name, exe = get_process_info(pid)
    is_uwp = class_name == UWP_FRAME_CLASS or name.lower() == UWP_FRAME_PROCESS
    extra: dict = {}
    if is_uwp:
        real_pid = find_uwp_app_pid(hwnd)
        if real_pid:
            real_name, real_exe = get_process_info(real_pid)
            if real_name:
                extra["frame_process"] = name
                name, exe = real_name, real_exe
    return WindowInfo(
        hwnd=hwnd,
        title=get_window_text(hwnd),
        class_name=class_name,
        pid=pid,
        process_name=name,
        exe_path=exe,
        is_uwp=is_uwp,
        elevated=is_process_elevated(pid),
        extra=extra,
    )


def enum_candidate_windows(exclude_pids: Iterable[int] = (), exclude_hwnds: Iterable[int] = ()) -> list[WindowInfo]:
    """Return manageable top-level windows (see :func:`is_candidate_window`)."""
    pids = set(exclude_pids)
    skip = set(exclude_hwnds)
    result = []
    for hwnd in enum_top_level_windows():
        if hwnd in skip or not is_candidate_window(hwnd, pids):
            continue
        result.append(describe_window(hwnd))
    return result


def find_uwp_app_pid(frame_hwnd: int) -> int:
    """For an ApplicationFrameWindow, return the PID of the hosted UWP app (0 if suspended/unknown)."""
    frame_pid = get_pid(frame_hwnd)
    found = 0

    def _cb(child: int, _: object) -> bool:
        nonlocal found
        if get_class_name(child) == UWP_CORE_CLASS:
            pid = get_pid(child)
            if pid and pid != frame_pid:
                found = pid
                return False
        return True

    try:
        win32gui.EnumChildWindows(frame_hwnd, _cb, None)
    except pywintypes.error as exc:
        if exc.winerror not in (0,):  # returning False from the callback reports error 0
            log.debug("EnumChildWindows failed for %#x: %s", frame_hwnd, exc)
    return found


def title_matches(title: str, pattern: str) -> bool:
    """Case-insensitive glob match of a window title against a saved pattern."""
    return fnmatch.fnmatch(title.lower(), (pattern or "*").lower())


def suggest_title_pattern(title: str, exact_fallback: bool = False) -> str:
    """Derive a stable title pattern, e.g. 'Inbox - Outlook' -> '* - Outlook'.

    Titles without a separator give '*' unless ``exact_fallback`` asks for the title itself.
    """
    for sep in (" - ", " — ", " | "):
        if sep in title:
            return "*" + sep + title.rsplit(sep, 1)[1]
    return title.replace("[", "[[]") if exact_fallback and title else "*"


def zorder_index(hwnd: int) -> int:
    """Return the position of a top-level window in the global z-order (0 = topmost), -1 if absent."""
    try:
        return enum_top_level_windows().index(hwnd)
    except ValueError:
        return -1


# --------------------------------------------------------------------------- elevation


def _token_elevated(process_handle: int) -> Optional[bool]:
    """Return the TokenElevation flag of a process handle, None if it cannot be read."""
    token = wintypes.HANDLE()
    if not _OpenProcessToken(process_handle, TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        elevation = wintypes.DWORD()
        size = wintypes.DWORD()
        if not _GetTokenInformation(token, TOKEN_ELEVATION_CLASS, ctypes.byref(elevation), ctypes.sizeof(elevation), ctypes.byref(size)):
            _warn("GetTokenInformation(TokenElevation)")
            return None
        return bool(elevation.value)
    finally:
        _CloseHandle(token)


def is_current_process_elevated() -> bool:
    """Return True if Dockyard itself runs as administrator."""
    return bool(_token_elevated(_GetCurrentProcess()))


def is_process_elevated(pid: int) -> Optional[bool]:
    """Return True if another process runs elevated, None if unknown.

    A non-elevated caller usually cannot open an elevated process's token; that
    access-denied result is itself treated as "elevated".
    """
    if not pid:
        return None
    handle = _OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        code = ctypes.get_last_error()
        return True if code == ERROR_ACCESS_DENIED and not is_current_process_elevated() else None
    try:
        elevated = _token_elevated(handle)
        if elevated is None:
            code = ctypes.get_last_error()
            if code == ERROR_ACCESS_DENIED and not is_current_process_elevated():
                return True
        return elevated
    finally:
        _CloseHandle(handle)


def relaunch_as_admin(executable: str, params: str, workdir: str) -> bool:
    """Start ``executable`` elevated via the UAC prompt; returns True if it launched."""
    result = _ShellExecuteW(None, "runas", executable, params, workdir, 1)
    ok = _h(result) > 32
    if not ok:
        log.error("ShellExecute(runas) failed with code %s", _h(result))
    return ok


# --------------------------------------------------------------------------- icons


def get_window_icon_handle(hwnd: int, big: bool = True) -> int:
    """Return the HICON a window uses (owned by that window; do not destroy), 0 if none."""
    kinds = (ICON_BIG, ICON_SMALL2, ICON_SMALL) if big else (ICON_SMALL2, ICON_SMALL, ICON_BIG)
    for kind in kinds:
        result = ctypes.c_size_t()
        ok = _SendMessageTimeoutW(hwnd, WM_GETICON, kind, 0, SMTO_ABORTIFHUNG | SMTO_BLOCK, 100, ctypes.byref(result))
        if ok and result.value:
            return int(result.value)
    for index in ((GCLP_HICON, GCLP_HICONSM) if big else (GCLP_HICONSM, GCLP_HICON)):
        value = _GetClassLongPtrW(hwnd, index)
        if value:
            return int(value)
    return 0


def extract_exe_icon_handle(exe_path: str, size: int = 48) -> int:
    """Extract an exe's icon at ``size`` pixels; the caller must call :func:`destroy_icon`."""
    if not exe_path or not os.path.exists(exe_path):
        return 0
    large = wintypes.HICON()
    hr = _SHDefExtractIconW(exe_path, 0, 0, ctypes.byref(large), None, size & 0xFFFF)
    if hr != 0 or not large:
        log.debug("SHDefExtractIcon hr=%#x for %s", hr & 0xFFFFFFFF, exe_path)
        return 0
    return _h(large.value)


def destroy_icon(hicon: int) -> None:
    """Destroy an icon this process created."""
    if hicon and not _DestroyIcon(hicon):
        _warn("DestroyIcon")


_INVERT = bytes(255 - i for i in range(256))


def icon_to_bgra(hicon: int) -> Optional[tuple[int, int, bytes]]:
    """Convert an HICON to (width, height, top-down BGRA bytes with straight alpha)."""
    info = ICONINFO()
    if not _GetIconInfo(hicon, ctypes.byref(info)):
        _warn("GetIconInfo")
        return None
    hdc = _CreateCompatibleDC(None)
    try:
        bmp = BITMAP()
        source = info.hbmColor or info.hbmMask
        if not _GetObjectW(source, ctypes.sizeof(bmp), ctypes.byref(bmp)):
            _warn("GetObject(icon bitmap)")
            return None
        width = bmp.bmWidth
        height = bmp.bmHeight if info.hbmColor else bmp.bmHeight // 2
        if width <= 0 or height <= 0:
            return None

        def read(bitmap: int, rows: int) -> Optional[bytearray]:
            header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -rows, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = (ctypes.c_ubyte * (width * rows * 4))()
            if _GetDIBits(hdc, bitmap, 0, rows, buf, ctypes.byref(header), 0) != rows:
                _warn("GetDIBits")
                return None
            return bytearray(buf)

        if info.hbmColor:
            pixels = read(info.hbmColor, height)
            if pixels is None:
                return None
            if not any(pixels[3::4]) and info.hbmMask:  # no alpha channel: derive it from the AND mask
                mask = read(info.hbmMask, height)
                if mask is not None:
                    pixels[3::4] = bytes(mask[0::4]).translate(_INVERT)
                else:
                    pixels[3::4] = b"\xff" * (width * height)
        else:  # monochrome icon: top half is the AND mask, bottom half the XOR image
            both = read(info.hbmMask, height * 2)
            if both is None:
                return None
            half = width * height * 4
            pixels = both[half:]
            pixels[3::4] = bytes(both[:half][0::4]).translate(_INVERT)
        return width, height, bytes(pixels)
    finally:
        _DeleteDC(hdc)
        if info.hbmColor:
            _DeleteObject(info.hbmColor)
        if info.hbmMask:
            _DeleteObject(info.hbmMask)


def get_icon_bgra(hwnd: int, exe_path: str = "", size: int = 48) -> Optional[tuple[int, int, bytes]]:
    """Return the best available icon for a window as BGRA: its own big icon, else the exe icon."""
    best: Optional[tuple[int, int, bytes]] = None
    if hwnd and is_window(hwnd):
        handle = get_window_icon_handle(hwnd, big=True)
        if handle:
            best = icon_to_bgra(handle)
    if best is None or best[0] < 32:
        exe_icon = extract_exe_icon_handle(exe_path, size)
        if exe_icon:
            try:
                from_exe = icon_to_bgra(exe_icon)
            finally:
                destroy_icon(exe_icon)
            if from_exe is not None and (best is None or from_exe[0] > best[0]):
                best = from_exe
    return best


# --------------------------------------------------------------------------- WinEvent hooks


def set_win_event_hook(event_min: int, event_max: int, callback: Callable, pid: int = 0) -> tuple[int, object]:
    """Install an out-of-context WinEvent hook; returns (hook handle, ctypes callback to keep alive)."""
    proc = WINEVENTPROC(callback)
    WINEVENT_OUTOFCONTEXT = 0x0000
    WINEVENT_SKIPOWNPROCESS = 0x0002
    hook = _SetWinEventHook(event_min, event_max, None, proc, pid, 0, WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS)
    if not hook:
        _raise(f"SetWinEventHook({event_min:#x}-{event_max:#x})")
    return _h(hook), proc


def unhook_win_event(hook: int) -> None:
    """Remove a WinEvent hook."""
    if hook and not _UnhookWinEvent(hook):
        _warn("UnhookWinEvent")


# --------------------------------------------------------------------------- DWM thumbnails


def register_thumbnail(dest_hwnd: int, src_hwnd: int) -> int:
    """Register a live DWM thumbnail of ``src_hwnd`` inside top-level window ``dest_hwnd``."""
    thumb = wintypes.HANDLE()
    hr = _DwmRegisterThumbnail(dest_hwnd, src_hwnd, ctypes.byref(thumb))
    if hr != 0:
        _raise("DwmRegisterThumbnail", src_hwnd, code=hr)
    return _h(thumb.value)


def thumbnail_source_size(thumb: int) -> tuple[int, int]:
    """Return the size of a thumbnail's source window."""
    size = wintypes.SIZE()
    hr = _DwmQueryThumbnailSourceSize(thumb, ctypes.byref(size))
    if hr != 0:
        _warn("DwmQueryThumbnailSourceSize", code=hr)
        return (0, 0)
    return (size.cx, size.cy)


def update_thumbnail(thumb: int, dest: tuple[int, int, int, int], visible: bool = True) -> None:
    """Position a thumbnail inside its destination window (client coordinates, physical px)."""
    props = DWM_THUMBNAIL_PROPERTIES()
    props.dwFlags = DWM_TNP_RECTDESTINATION | DWM_TNP_VISIBLE | DWM_TNP_OPACITY | DWM_TNP_SOURCECLIENTAREAONLY
    props.rcDestination = RECT(*dest)
    props.opacity = 255
    props.fVisible = visible
    props.fSourceClientAreaOnly = False
    hr = _DwmUpdateThumbnailProperties(thumb, ctypes.byref(props))
    if hr != 0:
        _warn("DwmUpdateThumbnailProperties", code=hr)


def unregister_thumbnail(thumb: int) -> None:
    """Remove a DWM thumbnail."""
    if thumb:
        hr = _DwmUnregisterThumbnail(thumb)
        if hr != 0:
            _warn("DwmUnregisterThumbnail", code=hr)


# --------------------------------------------------------------------------- process helpers


def current_pid() -> int:
    """Return Dockyard's own process id."""
    return os.getpid()


def process_exists(pid: int) -> bool:
    """Return True if a process with this PID is running."""
    return psutil.pid_exists(pid)
