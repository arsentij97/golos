"""Puts text at the cursor of whatever program is in the foreground, on Windows.

The text goes through the clipboard and Ctrl+V: that is the only way that is instant for long text and works
with emoji and line breaks in practically every program. The user's clipboard is put back afterwards.
Clipboard contents are private: never log them.
"""
from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from ctypes import wintypes

log = logging.getLogger(__name__)

MODIFIER_WAIT = 3.0  # how long to wait for the user to let go of Ctrl/Win/Alt/Shift
CLIPBOARD_WAIT = 1.0  # how long another program may keep the clipboard locked
RESTORE_DELAY = 0.6  # time for the target to read the text before the old clipboard comes back
SAVE_BUDGET = 1.5  # Excel and others produce clipboard formats on demand, which can take very long
ENTER_DELAY = 0.25  # programs like Chrome handle a paste asynchronously
INJECT_GUARD = 0.05

# Terminals where Ctrl+V does not paste.
SHIFT_INSERT_APPS = {"mintty.exe", "putty.exe", "kitty.exe"}

VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
VK_RETURN, VK_INSERT, VK_V = 0x0D, 0x2D, 0x56
_MODIFIERS = (VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)

# --- Win32 declarations ----------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)


def _declare(dll, name, restype, *argtypes):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = restype, argtypes


_W = wintypes
_P = ctypes.c_void_p
_EnumProc = ctypes.WINFUNCTYPE(_W.BOOL, _W.HWND, _W.LPARAM)


class _MOUSEINPUT(ctypes.Structure):  # only here to give INPUT its real size
    _fields_ = [("dx", _W.LONG), ("dy", _W.LONG), ("mouseData", _W.DWORD), ("dwFlags", _W.DWORD),
                ("time", _W.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", _W.WORD), ("wScan", _W.WORD), ("dwFlags", _W.DWORD),
                ("time", _W.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", _W.DWORD), ("u", _INPUTUNION)]


_declare(user32, "SendInput", _W.UINT, _W.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
_declare(user32, "MapVirtualKeyW", _W.UINT, _W.UINT, _W.UINT)
_declare(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
_declare(user32, "GetForegroundWindow", _W.HWND)
_declare(user32, "GetWindowThreadProcessId", _W.DWORD, _W.HWND, _P)
_declare(user32, "EnumChildWindows", _W.BOOL, _W.HWND, _EnumProc, _W.LPARAM)
_declare(user32, "SendMessageTimeoutW", ctypes.c_ssize_t, _W.HWND, _W.UINT, _W.WPARAM, _W.LPARAM, _W.UINT, _W.UINT, _P)
_declare(user32, "CreateWindowExW", _W.HWND, _W.DWORD, _W.LPCWSTR, _W.LPCWSTR, _W.DWORD, ctypes.c_int, ctypes.c_int,
         ctypes.c_int, ctypes.c_int, _W.HWND, _P, _P, _P)
_declare(user32, "DestroyWindow", _W.BOOL, _W.HWND)
_declare(user32, "PeekMessageW", _W.BOOL, ctypes.POINTER(_W.MSG), _W.HWND, _W.UINT, _W.UINT, _W.UINT)
_declare(user32, "DispatchMessageW", ctypes.c_ssize_t, ctypes.POINTER(_W.MSG))
_declare(user32, "MsgWaitForMultipleObjects", _W.DWORD, _W.DWORD, _P, _W.BOOL, _W.DWORD, _W.DWORD)
_declare(user32, "OpenClipboard", _W.BOOL, _W.HWND)
_declare(user32, "CloseClipboard", _W.BOOL)
_declare(user32, "EmptyClipboard", _W.BOOL)
_declare(user32, "GetClipboardOwner", _W.HWND)
_declare(user32, "EnumClipboardFormats", _W.UINT, _W.UINT)
_declare(user32, "GetClipboardFormatNameW", ctypes.c_int, _W.UINT, _W.LPWSTR, ctypes.c_int)
_declare(user32, "RegisterClipboardFormatW", _W.UINT, _W.LPCWSTR)
_declare(user32, "GetClipboardData", _W.HANDLE, _W.UINT)
_declare(user32, "SetClipboardData", _W.HANDLE, _W.UINT, _W.HANDLE)
_declare(kernel32, "GlobalAlloc", _P, _W.UINT, ctypes.c_size_t)
_declare(kernel32, "GlobalLock", _P, _P)
_declare(kernel32, "GlobalUnlock", _W.BOOL, _P)
_declare(kernel32, "GlobalSize", ctypes.c_size_t, _P)
_declare(kernel32, "GlobalFree", _P, _P)
_declare(kernel32, "OpenProcess", _W.HANDLE, _W.DWORD, _W.BOOL, _W.DWORD)
_declare(kernel32, "CloseHandle", _W.BOOL, _W.HANDLE)
_declare(kernel32, "QueryFullProcessImageNameW", _W.BOOL, _W.HANDLE, _W.DWORD, _W.LPWSTR, _P)
_declare(advapi32, "OpenProcessToken", _W.BOOL, _W.HANDLE, _W.DWORD, _P)
_declare(advapi32, "GetTokenInformation", _W.BOOL, _W.HANDLE, ctypes.c_int, _P, _W.DWORD, _P)
_declare(advapi32, "GetSidSubAuthorityCount", ctypes.POINTER(ctypes.c_ubyte), _P)
_declare(advapi32, "GetSidSubAuthority", ctypes.POINTER(_W.DWORD), _P, _W.DWORD)

# --- keyboard --------------------------------------------------------------------------------------

_KEYEVENTF_EXTENDEDKEY, _KEYEVENTF_KEYUP = 1, 2
_EXTENDED = {VK_INSERT, VK_LWIN, VK_RWIN}
_injecting_until = 0.0


def is_injecting() -> bool:
    """True while our own keystrokes may show up as pressed keys. The hotkey listener ignores them."""
    return time.monotonic() < _injecting_until


def send_keys(*keys: tuple[int, bool], guard: bool = True) -> bool:
    """Send (virtual key, is_down) events in one go. False if Windows did not accept them."""
    global _injecting_until
    events = (_INPUT * len(keys))()
    for event, (vk, down) in zip(events, keys):
        flags = (0 if down else _KEYEVENTF_KEYUP) | (_KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0)
        event.type = 1
        event.ki = _KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)
    if guard:
        _injecting_until = time.monotonic() + INJECT_GUARD
    return user32.SendInput(len(events), events, ctypes.sizeof(_INPUT)) == len(events)


def _tap(modifier: int, key: int) -> bool:
    return send_keys((modifier, True), (key, True), (key, False), (modifier, False))


def _wait_modifiers_released(timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in _MODIFIERS):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.005)
    return True


# --- foreground window -----------------------------------------------------------------------------

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 8
_TokenIntegrityLevel = 25


def _window_pid(hwnd) -> int:
    pid = _W.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _process_name(pid: int) -> str:
    process = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = _W.DWORD(len(buf))
        ok = kernel32.QueryFullProcessImageNameW(process, 0, buf, ctypes.byref(size))
        return os.path.basename(buf.value) if ok else ""
    finally:
        kernel32.CloseHandle(process)


def _integrity(pid: int) -> int | None:
    """Integrity level of a process (0x2000 normal, 0x3000 administrator); None if Windows won't tell us."""
    process = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    token = _W.HANDLE()
    try:
        if not advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            return None
        buf = (ctypes.c_size_t * 32)()  # TOKEN_MANDATORY_LABEL: a SID pointer, attributes, then the SID
        size = _W.DWORD()
        if not advapi32.GetTokenInformation(token, _TokenIntegrityLevel, buf, ctypes.sizeof(buf), ctypes.byref(size)):
            return None
        sid = buf[0]
        return advapi32.GetSidSubAuthority(sid, advapi32.GetSidSubAuthorityCount(sid)[0] - 1)[0]
    finally:
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(process)


def _accepts_input(hwnd) -> bool:
    """Windows silently drops keystrokes sent to a program with more rights than ours."""
    theirs, ours = _integrity(_window_pid(hwnd)), _integrity(os.getpid())
    return theirs is not None and theirs <= (ours or 0x2000)


def foreground_app() -> str:
    """Executable name of the program the user is in, or "" if unknown."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    pid = _window_pid(hwnd)
    name = _process_name(pid)
    if name.lower() == "applicationframehost.exe":  # Store apps live in a child window of this host
        found = []

        @_EnumProc
        def visit(child, _):
            child_pid = _window_pid(child)
            if child_pid != pid:
                found.append(child_pid)
            return not found

        user32.EnumChildWindows(hwnd, visit, 0)
        name = (_process_name(found[0]) if found else "") or name
    return name


# --- clipboard -------------------------------------------------------------------------------------

_CF_UNICODETEXT, _CF_HDROP = 13, 15
# Handles to graphics objects, not memory blocks. Windows also offers bitmaps as CF_DIB, which is copied.
_NOT_MEMORY = {2, 3, 9, 14, *range(0x80, 0x90), *range(0x200, 0x400)}
_OLE_INTERNAL = {"DataObject", "Ole Private Data"}  # meaningless without the program that put them there
_GMEM_MOVEABLE = 2

_FMT_HTML = user32.RegisterClipboardFormatW("HTML Format")
_FMT_RTF = user32.RegisterClipboardFormatW("Rich Text Format")
_PRIVATE_MARKS = [
    (user32.RegisterClipboardFormatW(name), b"\0\0\0\0")
    for name in ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
                 "CanUploadToCloudClipboard")
]


class _Clipboard:
    """`with _Clipboard(hwnd) as ok:` opens the clipboard, retrying while another program holds it."""

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.ok = False

    def __enter__(self) -> bool:
        deadline = time.monotonic() + CLIPBOARD_WAIT
        while True:
            self.ok = bool(user32.OpenClipboard(self.hwnd))
            if self.ok or time.monotonic() > deadline:
                return self.ok
            time.sleep(0.01)

    def __exit__(self, *_):
        if self.ok:
            user32.CloseClipboard()


def _format_name(fmt: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    return buf.value if user32.GetClipboardFormatNameW(fmt, buf, 256) else ""


def _read_clipboard() -> list[tuple[int, bytes]]:
    """Copy everything that can be copied. The clipboard must be open."""
    formats, fmt = [], 0
    while fmt := user32.EnumClipboardFormats(fmt):
        if fmt not in _NOT_MEMORY and _format_name(fmt) not in _OLE_INTERNAL:
            formats.append(fmt)
    # Fetch what matters most first, in case the owner is slow; put back in the original order.
    important = (_CF_UNICODETEXT, _CF_HDROP, _FMT_HTML, _FMT_RTF)
    data = {}
    deadline = time.monotonic() + SAVE_BUDGET
    for fmt in sorted(formats, key=lambda f: f not in important):
        if time.monotonic() > deadline:
            log.warning("clipboard owner is slow, some formats will not be restored")
            break
        handle = user32.GetClipboardData(fmt)
        if not handle:
            continue
        size = kernel32.GlobalSize(handle)
        pointer = kernel32.GlobalLock(handle) if size else None
        if pointer:
            data[fmt] = ctypes.string_at(pointer, size)
            kernel32.GlobalUnlock(handle)
    return [(fmt, data[fmt]) for fmt in formats if fmt in data]


def _write_clipboard(items: list[tuple[int, bytes]]) -> bool:
    """Replace the clipboard contents. It must be open with our window. True if the first item was stored."""
    user32.EmptyClipboard()
    stored = []
    for fmt, data in items:
        handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, max(len(data), 1))
        pointer = kernel32.GlobalLock(handle) if handle else None
        if not pointer:
            stored.append(False)
            continue
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        stored.append(bool(user32.SetClipboardData(fmt, handle)))
        if not stored[-1]:
            kernel32.GlobalFree(handle)
    return bool(stored) and stored[0]


def _encode_text(text: str) -> bytes:
    text = text.replace("\0", "").replace("\r\n", "\n").replace("\n", "\r\n")
    return (text + "\0").encode("utf-16-le", "surrogatepass")


def _pump_messages(seconds: float) -> None:
    """Wait while answering messages: a window that owns the clipboard must not leave other programs hanging."""
    deadline = time.monotonic() + seconds
    msg = _W.MSG()
    while (left := deadline - time.monotonic()) > 0:
        user32.MsgWaitForMultipleObjects(0, None, False, int(left * 1000) + 1, 0x04FF)
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            user32.DispatchMessageW(ctypes.byref(msg))


# --- public ----------------------------------------------------------------------------------------

_insert_lock = threading.Lock()
_restorer: threading.Thread | None = None
_last_paste: tuple[int, float] = (0, -1e9)  # window, time


def insert_text(text: str) -> bool:
    """Paste at the cursor. Returns once Ctrl+V is sent; the old clipboard comes back in the background."""
    global _restorer
    if not text:
        return True
    with _insert_lock:
        if _restorer:  # otherwise our own previous text would be saved as the user's clipboard
            _restorer.join()
        sent = threading.Event()
        result = [False]

        def work():
            try:
                _paste(text, result, sent)
            except Exception:
                log.exception("paste failed")
            finally:
                sent.set()

        # Not a daemon: when the app quits right after a paste, the clipboard is still restored.
        _restorer = threading.Thread(target=work, name="golos-paste")
        _restorer.start()
        sent.wait()
        return result[0]


def _paste(text: str, result: list[bool], sent: threading.Event) -> None:
    global _last_paste
    if not _wait_modifiers_released(MODIFIER_WAIT):
        log.warning("not pasting: a modifier key is still held down")
        return
    target = user32.GetForegroundWindow()
    if not target or not _accepts_input(target):
        log.warning("not pasting: no window that accepts our keystrokes")
        return
    # A window of our own makes us the clipboard owner, which tells later whether someone else replaced the
    # contents. It is destroyed right after, so Windows never has to ask us for anything.
    hwnd = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, _W.HWND(-3), None, None, None)
    try:
        with _Clipboard(hwnd) as opened:
            if not opened:
                log.warning("not pasting: another program holds the clipboard")
                return
            saved = _read_clipboard()
            ready = _write_clipboard([(_CF_UNICODETEXT, _encode_text(text)), *_PRIVATE_MARKS])
        if ready and user32.GetForegroundWindow() == target and _wait_modifiers_released(MODIFIER_WAIT):
            if _process_name(_window_pid(target)).lower() in SHIFT_INSERT_APPS:
                result[0] = _tap(VK_SHIFT, VK_INSERT)
            else:
                result[0] = _tap(VK_CONTROL, VK_V)
            _last_paste = (target, time.monotonic())
        sent.set()
        if result[0]:
            _pump_messages(RESTORE_DELAY)
        _restore(hwnd, saved)
    finally:
        user32.DestroyWindow(hwnd)


def _restore(hwnd, saved: list[tuple[int, bytes]]) -> None:
    with _Clipboard(hwnd) as opened:
        if not opened:
            log.warning("could not restore the clipboard: another program holds it")
        elif user32.GetClipboardOwner() == hwnd:  # otherwise the user has copied something new: keep that
            marks = {fmt for fmt, _ in _PRIVATE_MARKS}
            # Already in the clipboard history from the first time, so don't add it twice.
            _write_clipboard([item for item in saved if item[0] not in marks] + (_PRIVATE_MARKS if saved else []))


def wait_for_restore(timeout: float = 2.0) -> None:
    """Call before a hard exit, so the user's clipboard is not left holding our text."""
    if _restorer:
        _restorer.join(timeout)


def press_enter() -> None:
    """Press Enter once, after a paste just sent by insert_text() has been handled by the target."""
    target, pasted_at = _last_paste
    after_paste = time.monotonic() - pasted_at < 2
    if after_paste:
        time.sleep(max(0.0, pasted_at + ENTER_DELAY - time.monotonic()))
    if not _wait_modifiers_released(MODIFIER_WAIT):
        return
    hwnd = user32.GetForegroundWindow()
    if not hwnd or (after_paste and hwnd != target):  # Enter in some other window could do harm
        log.warning("not pressing Enter: another window is active now")
        return
    # Returns when the target is answering messages again, i.e. it is not still busy with a long paste.
    user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 2, 2000, None)
    if user32.GetForegroundWindow() == hwnd:
        send_keys((VK_RETURN, True), (VK_RETURN, False))
