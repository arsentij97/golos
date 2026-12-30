"""Runs the macOS branch of golos.ui.native against a fake AppKit. Started by test_ui.py in its own process."""
import os
import sys
import types
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.stderr.reconfigure(encoding="utf-8")
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402  (before the platform is faked)

app = QApplication([])
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.platform = "darwin"

BITS = {"NSEventModifierFlagShift": 1 << 17, "NSEventModifierFlagControl": 1 << 18, "NSEventModifierFlagOption": 1 << 19,
        "NSEventModifierFlagCommand": 1 << 20, "NSEventModifierFlagFunction": 1 << 23,
        "NSEventMaskKeyDown": 1 << 10, "NSEventMaskKeyUp": 1 << 11, "NSEventMaskFlagsChanged": 1 << 12,
        "NSEventTypeKeyDown": 10, "NSEventTypeKeyUp": 11, "NSEventTypeFlagsChanged": 12, "NSStatusWindowLevel": 25,
        "NSWindowCollectionBehaviorCanJoinAllSpaces": 1, "NSWindowCollectionBehaviorStationary": 1 << 4,
        "NSWindowCollectionBehaviorIgnoresCycle": 1 << 6, "NSWindowCollectionBehaviorFullScreenAuxiliary": 1 << 8,
        "NSWindowStyleMaskNonactivatingPanel": 1 << 7, "NSApplicationActivateIgnoringOtherApps": 2}


class Window:
    def __init__(self):
        self.calls, self.mask = {}, 0

    def styleMask(self):
        return self.mask

    def setStyleMask_(self, mask):
        self.mask = mask

    def respondsToSelector_(self, name):
        return name == "_setPreventsActivation:"

    def orderFrontRegardless(self):
        self.calls["front"] = True

    def __getattr__(self, name):
        return lambda value: self.calls.__setitem__(name, value)


def rect(x, y, w, h):
    return types.SimpleNamespace(origin=types.SimpleNamespace(x=x, y=y), size=types.SimpleNamespace(width=w, height=h))


window, monitors = Window(), []
primary = types.SimpleNamespace(frame=lambda: rect(0, 0, 1440, 900))
second = types.SimpleNamespace(frame=lambda: rect(1440, -180, 1920, 1080))
AppKit = types.ModuleType("AppKit")
vars(AppKit).update(BITS, NSScreen=types.SimpleNamespace(mainScreen=lambda: second, screens=lambda: [primary, second]),
                    NSEvent=types.SimpleNamespace(
                        addLocalMonitorForEventsMatchingMask_handler_=lambda mask, f: monitors.append(f) or f,
                        removeMonitor_=monitors.remove))
sys.modules["AppKit"] = AppKit
sys.modules["objc"] = types.SimpleNamespace(
    objc_object=lambda c_void_p: types.SimpleNamespace(window=lambda: window))

from golos.ui import native, theme  # noqa: E402

assert native.MAC and native.active_screen_corner() == (1440, 0)
QApplication.platformName = staticmethod(lambda: "cocoa")
native.QGuiApplication = QApplication
native.pin_overlay(QWidget(), clickable=False)
assert window.calls == {"setLevel_": 25, "setCollectionBehavior_": 0b101010001, "setHidesOnDeactivate_": False,
                        "_setPreventsActivation_": True, "setIgnoresMouseEvents_": True, "front": True}
assert window.mask == 1 << 7
native.set_click_through(QWidget(), False)
assert window.calls["setIgnoresMouseEvents_"] is False
assert "font-family" not in theme.stylesheet(theme.LIGHT)
assert theme.tray_icon("ready").isMask() and not theme.tray_icon("recording").isMask()


def send(kind, code, flags=0):
    event = types.SimpleNamespace(keyCode=lambda: code, type=lambda: BITS["NSEventType" + kind], modifierFlags=lambda: flags)
    assert monitors[0](event) is None


useless = []
watcher = native.KeyWatcher(lambda: useless.append(1))
watcher.start()
option, command = BITS["NSEventModifierFlagOption"], BITS["NSEventModifierFlagCommand"]
send("FlagsChanged", 61, option)
send("FlagsChanged", 55, option | command)
assert watcher.held() == {61, 55}
send("FlagsChanged", 58, option | command)
send("FlagsChanged", 58, option | command)  # the left Option goes up, the right one is still down
assert watcher.held() == {61, 55}
send("KeyDown", 101)
send("KeyUp", 101)
send("KeyDown", 0)  # the letter A
send("FlagsChanged", 61, command)
assert watcher.held() == {55} and useless == [1]
watcher.stop()
assert not monitors
