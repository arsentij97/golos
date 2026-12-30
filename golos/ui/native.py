"""The few things Qt cannot do itself, for Windows and macOS. The rest of the UI has no platform code."""
from __future__ import annotations

import sys
from collections.abc import Callable

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

MAC = sys.platform == "darwin"


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    FONT = "Segoe UI"
    LOGIN_TEXT = "Запускать вместе с Windows"
    ESC = 0x1B
    # Key code -> config id. Left and right are told apart where the config can.
    KEYS = {0xA2: "ctrl", 0xA3: "rctrl", 0x5B: "win", 0x5C: "win", 0xA4: "alt", 0xA5: "ralt", 0xA0: "shift",
            0xA1: "rshift", 0x14: "capslock", 0x13: "pause", 0x2D: "insert", 0x91: "scrolllock",
            0x05: "mouse4", 0x06: "mouse5", **{0x70 + i: f"f{i + 1}" for i in range(24)}}
    ALTGR = (0xA2, 0xA5)  # Windows reports AltGr as right Alt plus a left Ctrl nobody pressed
    PRESETS = [["ctrl", "win"], ["rctrl"], ["ralt"], ["f9"], ["capslock"], ["mouse4"]]
    # Alone, these take part in too many ordinary shortcuts and capital letters.
    NOT_ALONE = ("ctrl", "win", "alt", "shift", "rshift")
    ALIASES: dict[str, str] = {}
    KEYS_HELP = "Можно Ctrl, Alt, Shift, Win, F1–F24, Caps Lock."

    GWL_EXSTYLE = -20
    WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = 0x8, 0x20, 0x80
    WS_EX_APPWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x40000, 0x80000, 0x08000000
    _HWND_TOPMOST = -1
    _SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE = 0x1, 0x2, 0x10

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]

    user32 = ctypes.WinDLL("user32")  # a private handle: argtypes set here do not leak into other modules
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, wintypes.UINT]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    user32.GetAsyncKeyState.restype = ctypes.c_short

    def active_screen_corner() -> tuple[int, int] | None:
        """Top-left corner of the screen with the active window, as QScreen.geometry() reports it."""
        window = user32.GetForegroundWindow()
        if not window:
            return None
        info = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
        if not user32.GetMonitorInfoW(user32.MonitorFromWindow(window, 2), ctypes.byref(info)):
            return None
        return info.rcMonitor.left, info.rcMonitor.top  # Qt scales a screen's size but keeps its physical corner

    def pin_overlay(widget: QWidget, clickable: bool) -> None:
        """Always on top, never active, absent from the taskbar and Alt+Tab, click-through unless `clickable`."""
        if QGuiApplication.platformName() != "windows":
            return
        hwnd = int(widget.winId())
        old = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        new = (old | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~(WS_EX_APPWINDOW | WS_EX_TRANSPARENT)
        if not clickable:
            new |= WS_EX_TRANSPARENT
        if new != old:
            user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new)
        # Other always-on-top windows may have covered the pill since last time.
        user32.SetWindowPos(hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE)

    def set_click_through(widget: QWidget, on: bool) -> None:
        """Not needed: transparent pixels of a layered window never take clicks."""

    def active_app():
        return None

    def give_focus_back(app) -> None:
        """Not needed: a no-activate window does not take it."""

    def activate_app() -> None:
        """Not needed: Qt's activateWindow is enough."""

    class KeyWatcher:
        """Tells which hotkey-capable keys are down while the user picks a new hotkey."""

        def __init__(self, on_useless: Callable[[], None]):
            pass  # keys that do not fit reach the focused button as Qt events

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def held(self) -> set[int]:
            return {vk for vk in (*KEYS, ESC) if user32.GetAsyncKeyState(vk) & 0x8000}

elif MAC:
    import AppKit
    import objc

    FONT = ""  # the system font
    LOGIN_TEXT = "Запускать при входе в систему"
    ESC = 53
    # Virtual key codes from Carbon's Events.h -> config id.
    KEYS = {59: "ctrl", 62: "rctrl", 55: "cmd", 54: "rcmd", 58: "option", 61: "roption", 56: "shift", 60: "rshift",
            63: "fn", 122: "f1", 120: "f2", 99: "f3", 118: "f4", 96: "f5", 97: "f6", 98: "f7", 100: "f8", 101: "f9",
            109: "f10", 103: "f11", 111: "f12", 105: "f13", 107: "f14", 113: "f15", 106: "f16", 64: "f17", 79: "f18",
            80: "f19", 90: "f20"}
    ALTGR = ()
    PRESETS = [["roption"], ["fn"], ["ctrl", "option"], ["rcmd"], ["f9"]]
    NOT_ALONE = ("ctrl", "cmd", "option", "shift", "rshift")
    # Used when golos.hotkey names the Mac keys after their Windows counterparts.
    ALIASES = {"cmd": "win", "rcmd": "rwin", "option": "alt", "roption": "ralt"}
    KEYS_HELP = "Можно ⌃ Control, ⌥ Option, ⌘ Command, ⇧ Shift, Fn и F1–F20."
    _FLAGS = {59: AppKit.NSEventModifierFlagControl, 62: AppKit.NSEventModifierFlagControl,
              55: AppKit.NSEventModifierFlagCommand, 54: AppKit.NSEventModifierFlagCommand,
              58: AppKit.NSEventModifierFlagOption, 61: AppKit.NSEventModifierFlagOption,
              56: AppKit.NSEventModifierFlagShift, 60: AppKit.NSEventModifierFlagShift,
              63: AppKit.NSEventModifierFlagFunction}

    def _window(widget: QWidget):
        return objc.objc_object(c_void_p=int(widget.winId())).window()  # winId() is an NSView

    def active_screen_corner() -> tuple[int, int] | None:
        """Top-left corner of the screen with the keyboard focus, as QScreen.geometry() reports it."""
        screen = AppKit.NSScreen.mainScreen()
        if screen is None:
            return None
        frame, primary = screen.frame(), AppKit.NSScreen.screens()[0].frame()
        top = primary.size.height - (frame.origin.y + frame.size.height)  # AppKit counts from the bottom
        return round(frame.origin.x), round(top)

    def pin_overlay(widget: QWidget, clickable: bool) -> None:
        """Above everything, full-screen apps included, on every Space, and never active."""
        if QGuiApplication.platformName() != "cocoa":
            return
        window = _window(widget)
        window.setLevel_(AppKit.NSStatusWindowLevel)
        window.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces | AppKit.NSWindowCollectionBehaviorStationary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
        window.setHidesOnDeactivate_(False)
        if not window.styleMask() & AppKit.NSWindowStyleMaskNonactivatingPanel:
            window.setStyleMask_(window.styleMask() | AppKit.NSWindowStyleMaskNonactivatingPanel)
            # AppKit applies that flag fully only when a panel is created, and Qt creates it without (FB16484811).
            if window.respondsToSelector_("_setPreventsActivation:"):
                window._setPreventsActivation_(True)
        window.setIgnoresMouseEvents_(True)  # in "locked" the overlay lifts this while the pointer is on the pill
        window.orderFrontRegardless()

    def set_click_through(widget: QWidget, on: bool) -> None:
        if QGuiApplication.platformName() == "cocoa":
            _window(widget).setIgnoresMouseEvents_(on)

    def active_app():
        return AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()

    def give_focus_back(app) -> None:
        """In case a click on the overlay made this app active after all."""
        me = AppKit.NSRunningApplication.currentApplication()
        if app is not None and me.isActive() and app.processIdentifier() != me.processIdentifier():
            app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)

    def activate_app() -> None:
        """An app without a Dock icon is not brought forward by raising its window."""
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    class KeyWatcher:
        """Tells which hotkey-capable keys are down while the user picks a new hotkey.

        Watches only events sent to this app, so it needs no permission, and swallows them.
        """

        def __init__(self, on_useless: Callable[[], None]):
            self._on_useless = on_useless
            self._down: set[int] = set()
            self._monitor = None

        def start(self) -> None:
            self._down.clear()
            mask = AppKit.NSEventMaskKeyDown | AppKit.NSEventMaskKeyUp | AppKit.NSEventMaskFlagsChanged
            self._monitor = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, self._on_event)

        def stop(self) -> None:
            if self._monitor is not None:
                AppKit.NSEvent.removeMonitor_(self._monitor)
                self._monitor = None

        def held(self) -> set[int]:
            return set(self._down)

        def _on_event(self, event):
            code, kind = event.keyCode(), event.type()
            if kind == AppKit.NSEventTypeFlagsChanged:
                flag = _FLAGS.get(code, 0)
                if not event.modifierFlags() & flag:
                    self._down -= {c for c, f in _FLAGS.items() if f == flag}
                elif code in self._down:
                    self._down.discard(code)  # this side went up while the other one is still held
                else:
                    self._down.add(code)
            elif kind == AppKit.NSEventTypeKeyUp:
                self._down.discard(code)
            elif code in KEYS or code == ESC:
                self._down.add(code)
            else:
                self._on_useless()
            return None  # nothing else in the app should react to these keys


def present(window: QWidget) -> None:
    """Shows a normal window and brings it to the front, also for an app without a Dock icon."""
    window.show()
    activate_app()
    window.raise_()
    window.activateWindow()
