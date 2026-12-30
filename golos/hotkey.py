"""Global push-to-talk hotkey.

Key states are polled about 60-100 times a second instead of installing a keyboard hook: a hook written in Python
would sit in the path of every keystroke on the PC and make typing lag.
"""
from __future__ import annotations

import ctypes
import logging
import threading
from collections.abc import Callable
from ctypes import wintypes

from .inject import is_injecting, send_keys, user32

log = logging.getLogger(__name__)

POLL_MS = 10

KEY_NAMES: dict[str, str] = {
    "ctrl": "Ctrl", "lctrl": "Левый Ctrl", "rctrl": "Правый Ctrl",
    "win": "Win", "lwin": "Левый Win", "rwin": "Правый Win",
    "alt": "Alt", "lalt": "Левый Alt", "ralt": "Правый Alt",
    "shift": "Shift", "lshift": "Левый Shift", "rshift": "Правый Shift",
    "capslock": "Caps Lock", "pause": "Pause", "insert": "Insert", "scrolllock": "Scroll Lock",
    "mouse4": "Боковая кнопка мыши (назад)", "mouse5": "Боковая кнопка мыши (вперёд)",
    **{f"f{n}": f"F{n}" for n in range(1, 25)},
}

VK_ESCAPE, VK_CAPITAL = 0x1B, 0x14
_VKS: dict[str, tuple[int, ...]] = {
    "ctrl": (0xA2, 0xA3), "lctrl": (0xA2,), "rctrl": (0xA3,),
    "win": (0x5B, 0x5C), "lwin": (0x5B,), "rwin": (0x5C,),
    "alt": (0xA4, 0xA5), "lalt": (0xA4,), "ralt": (0xA5,),
    "shift": (0xA0, 0xA1), "lshift": (0xA0,), "rshift": (0xA1,),
    "capslock": (VK_CAPITAL,), "pause": (0x13, 0x03),  # Ctrl+Pause arrives as "Break"
    "insert": (0x2D,), "scrolllock": (0x91,), "mouse4": (0x05,), "mouse5": (0x06,),
    **{f"f{n}": (0x6F + n,) for n in range(1, 25)},
}
_MODIFIER_FLAGS = {0xA4: 1, 0xA5: 1, 0xA2: 2, 0xA3: 2, 0xA0: 4, 0xA1: 4, 0x5B: 8, 0x5C: 8}  # MOD_ALT/CONTROL/SHIFT/WIN
_MODIFIER_VKS = frozenset(_MODIFIER_FLAGS)
_MASK_VK = 0xE8  # unassigned: no program reacts to it
# Everything on the keyboard, without mouse buttons (clicking while dictating is fine), the side-less
# modifier codes, our mask key and Esc, which has its own meaning.
_SCANNED = tuple(vk for vk in range(0x08, 0xFF) if vk not in (0x10, 0x11, 0x12, VK_ESCAPE, _MASK_VK))


class ChordMachine:
    """Turns key states into "press" / "release" / "other" events. No Win32 in here."""

    def __init__(self, keys: list[str]):
        unknown = [k for k in keys if k not in _VKS]
        if unknown or not keys:
            raise ValueError(f"unknown hotkey: {keys}")
        self.groups = [_VKS[k] for k in keys]
        self.vks = {vk for group in self.groups for vk in group}
        # Right Alt on many layouts is AltGr, which Windows reports together with a made-up left Ctrl.
        self._allowed = self.vks | ({0xA2} if 0xA5 in self.vks else set())
        self.held = False
        self._blocked = False  # the chord came with an extra modifier: it is someone else's shortcut
        self._already_down: set[int] = set()
        self._other_sent = False

    def step(self, is_down: Callable[[int], bool]) -> list[str]:
        if not all(any(is_down(vk) for vk in group) for group in self.groups):
            self._blocked = False
            if self.held:
                self.held = False
                return ["release"]
            return []
        if self._blocked:
            return []
        if not self.held:
            if any(is_down(vk) for vk in _MODIFIER_VKS - self._allowed):
                self._blocked = True
                return []
            self.held = True
            self._other_sent = False
            # The last typed letter is often still down when the hotkey is pressed; that is not a shortcut.
            self._already_down = {vk for vk in _SCANNED if vk not in self._allowed and is_down(vk)}
            return ["press"]
        if self._other_sent:
            return []
        self._already_down = {vk for vk in self._already_down if is_down(vk)}
        if any(vk not in self._allowed and vk not in self._already_down and is_down(vk) for vk in _SCANNED):
            self._other_sent = True
            return ["other"]
        return []


class CancelMachine:
    """One cancel per recording. An Esc that was already down when recording began does not count."""

    def __init__(self):
        self.active = False
        self._armed = False

    def set_active(self, active: bool) -> None:
        if active != self.active:
            self.active, self._armed = active, False

    def step(self, esc_down: bool, hotkey_message: bool) -> bool:
        if not self.active:
            return False
        if hotkey_message or (esc_down and self._armed):
            self.active = False
            return True
        self._armed = self._armed or not esc_down
        return False


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
_WM_HOTKEY = 0x0312
_MOD_NOREPEAT = 0x4000
_ESC_ID, _ESC_CHORD_ID, _KEY_ID = 1, 2, 3


class Win32Keys:
    """The Windows side of the listener. Every method is called on the listener's thread."""

    def is_down(self, vk: int) -> bool:
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)

    def register(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        return bool(user32.RegisterHotKey(None, hotkey_id, modifiers | _MOD_NOREPEAT, vk))

    def unregister(self, hotkey_id: int) -> None:
        user32.UnregisterHotKey(None, hotkey_id)

    def wait(self, ms: int) -> list[int]:
        """Sleep up to `ms`; returns the ids of registered hotkeys pressed meanwhile."""
        user32.MsgWaitForMultipleObjects(0, None, False, ms, 0x04FF)
        msg, ids = wintypes.MSG(), []
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            if msg.message == _WM_HOTKEY:
                ids.append(msg.wParam)
        return ids

    def is_injecting(self) -> bool:
        return is_injecting()

    def mask_menu(self) -> None:
        """Another key between Win (or Alt) down and up keeps the Start menu (or the menu bar) closed."""
        send_keys((_MASK_VK, True), (_MASK_VK, False), guard=False)

    def tap_capslock(self) -> None:
        send_keys((VK_CAPITAL, True), (VK_CAPITAL, False))


class HotkeyListener:
    """Callbacks run on the listener's thread and should return quickly."""

    def __init__(self, keys: list[str], on_press, on_release, on_cancel, on_other_key, *, win32=None):
        self._callbacks = {"press": on_press, "release": on_release, "other": on_other_key, "cancel": on_cancel}
        self._win32 = win32 or Win32Keys()
        self._machine = ChordMachine(keys)
        self._new_machine: ChordMachine | None = None
        self._cancel = CancelMachine()
        self._recording = False  # set by the app, picked up on the listener's thread
        self._esc_grabbed = False
        self._registered: set[int] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), name="golos-hotkey", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """If the hotkey is held at this moment, on_release still fires."""
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(2)

    def set_keys(self, keys: list[str]) -> None:
        self._new_machine = ChordMachine(keys)

    def set_recording(self, active: bool) -> None:
        self._recording = active

    # --- listener thread ---

    def _run(self, stop: threading.Event) -> None:
        try:
            self._grab_main_key()
            while not stop.is_set():
                self.tick(self._win32.wait(POLL_MS))
        finally:
            for hotkey_id in list(self._registered):
                self._unregister(hotkey_id)
            self._esc_grabbed = False
            self._cancel.set_active(False)
            self._release_if_held()

    def tick(self, hotkey_ids: list[int] = ()) -> None:
        if self._new_machine:
            self._release_if_held()
            self._machine, self._new_machine = self._new_machine, None
            self._unregister(_KEY_ID)
            self._grab_main_key()
        self._update_cancel(hotkey_ids)
        if self._win32.is_injecting():
            return
        for event in self._machine.step(self._win32.is_down):
            if event == "press" and self._machine.vks & {0x5B, 0x5C, 0xA4, 0xA5}:
                self._win32.mask_menu()
            if event == "release" and VK_CAPITAL in self._machine.vks:
                self._win32.tap_capslock()  # undo the Caps Lock switch the press caused
            self._fire(event)

    def _update_cancel(self, hotkey_ids: list[int]) -> None:
        recording = self._recording
        if recording and not self._esc_grabbed:
            # Registering makes Windows keep Esc from the program in the foreground. With the hotkey still held,
            # Esc arrives as e.g. Ctrl+Win+Esc. If someone else has it, polling still notices the key.
            if not self._register(_ESC_ID, 0, VK_ESCAPE):
                log.info("Esc is taken by another program: it still cancels, but other programs see it too")
            if modifiers := self._chord_modifiers():
                self._register(_ESC_CHORD_ID, modifiers, VK_ESCAPE)
        elif self._esc_grabbed and not recording:
            self._unregister(_ESC_ID)
            self._unregister(_ESC_CHORD_ID)
        if recording != self._esc_grabbed:  # only on changes: after a cancel the app needs a moment to react
            self._esc_grabbed = recording
            self._cancel.set_active(recording)
        by_message = _ESC_ID in hotkey_ids or _ESC_CHORD_ID in hotkey_ids
        if self._cancel.step(self._win32.is_down(VK_ESCAPE), by_message):
            self._fire("cancel")

    def _chord_modifiers(self) -> int:
        flags = 0
        for vk in self._machine.vks & _MODIFIER_VKS:
            flags |= _MODIFIER_FLAGS[vk]
        return flags

    def _grab_main_key(self) -> None:
        """Keep a hotkey such as F9 from also reaching the program in the foreground.

        Not possible for modifiers, Caps Lock and mouse buttons, nor for one-sided modifiers, which Windows
        cannot tell apart here."""
        main = [g for g in self._machine.groups if not set(g) & (_MODIFIER_VKS | {VK_CAPITAL, 0x05, 0x06})]
        modifiers = [g for g in self._machine.groups if set(g) & _MODIFIER_VKS]
        if len(main) != 1 or len(main) + len(modifiers) != len(self._machine.groups):
            return
        if any(len(g) == 1 for g in modifiers):
            return
        flags = self._chord_modifiers()
        vk = main[0][-1] if flags & 2 else main[0][0]  # Ctrl+Pause has a key code of its own
        self._register(_KEY_ID, flags, vk)

    def _register(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        ok = self._win32.register(hotkey_id, modifiers, vk)
        if ok:
            self._registered.add(hotkey_id)
        return ok

    def _unregister(self, hotkey_id: int) -> None:
        if hotkey_id in self._registered:
            self._registered.discard(hotkey_id)
            self._win32.unregister(hotkey_id)

    def _release_if_held(self) -> None:
        if self._machine.held:
            self._machine.held = False
            self._fire("release")

    def _fire(self, event: str) -> None:
        try:
            self._callbacks[event]()
        except Exception:
            log.exception("hotkey callback %r failed", event)
