"""Global push-to-talk hotkey on macOS, through event taps.

An event tap sits in the path of the events it asks for, so while the user simply types, ours asks only for modifier
keys: ordinary typing never waits for Python. A second tap for the other keys is switched on only while the talk key
is held or a recording runs (for Esc), or if the talk key itself is an ordinary key such as F9.

The default is the right Option key: it does nothing by itself, exists on every Mac keyboard and is reachable
with the right thumb. Fn (Globe) is taken by macOS for switching the input language, emoji or Apple's dictation.
"""
from __future__ import annotations

import logging
import threading
import time

from .chord import ChordMachine

log = logging.getLogger(__name__)

# Virtual key codes from Carbon's Events.h; they name positions, so they are the same in every layout.
_CODES: dict[str, tuple[int, ...]] = {
    "ctrl": (59, 62), "lctrl": (59,), "rctrl": (62,),
    "option": (58, 61), "loption": (58,), "roption": (61,),
    "cmd": (55, 54), "lcmd": (55,), "rcmd": (54,),
    "shift": (56, 60), "lshift": (56,), "rshift": (60,),
    "fn": (63,),
    **{f"f{i + 1}": (code,) for i, code in enumerate(
        (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90))},
    "mouse4": (1003,), "mouse5": (1004,),  # 1000 + button number
}
KEY_NAMES: dict[str, str] = {
    "ctrl": "⌃ Control", "lctrl": "Левый ⌃ Control", "rctrl": "Правый ⌃ Control",
    "option": "⌥ Option", "loption": "Левый ⌥ Option", "roption": "Правый ⌥ Option",
    "cmd": "⌘ Command", "lcmd": "Левый ⌘ Command", "rcmd": "Правый ⌘ Command",
    "shift": "⇧ Shift", "lshift": "Левый ⇧ Shift", "rshift": "Правый ⇧ Shift",
    "fn": "Fn 🌐",
    **{f"f{n}": f"F{n}" for n in range(1, 21)},
    "mouse4": "Боковая кнопка мыши (назад)", "mouse5": "Боковая кнопка мыши (вперёд)",
}
_ESC, _FN, _CAPS_LOCK = 53, 63, 57
# Event flag of a modifier, then the device-dependent flag and key code of its left and right key (IOLLEvent.h).
_SIDES = (
    (1 << 18, 0x0001, 59, 0x2000, 62),  # Control
    (1 << 17, 0x0002, 56, 0x0004, 60),  # Shift
    (1 << 20, 0x0008, 55, 0x0010, 54),  # Command
    (1 << 19, 0x0020, 58, 0x0040, 61),  # Option
)
_FN_FLAG = 1 << 23
_MODIFIERS = frozenset((59, 62, 56, 60, 55, 54, 58, 61, _FN))
_SCANNED = tuple(code for code in range(128) if code not in (_ESC, _CAPS_LOCK))

FLAGS, DOWN, UP, TAP_WAS_OFF = "flags", "down", "up", "tap was off"
RETRY_SECONDS = 1.0
PROBE_SECONDS = 3.0


def _chord(keys: list[str]) -> ChordMachine:
    if not keys or any(k not in _CODES for k in keys):
        raise ValueError(f"unknown hotkey: {keys}")
    groups = [_CODES[k] for k in keys]
    # On a MacBook, F9 is typed as Fn+F9 unless the user has changed that in System Settings.
    fn = () if all(set(group) <= _MODIFIERS for group in groups) else (_FN,)
    return ChordMachine(groups, _MODIFIERS, _SCANNED, fn)


class HotkeyListener:
    """Callbacks run on the listener's thread and should return quickly.

    Until the user grants the permission, it keeps trying once a second, so no restart is needed afterwards."""

    def __init__(self, keys: list[str], on_press, on_release, on_cancel, on_other_key, *, system=None):
        self._callbacks = {"press": on_press, "release": on_release, "other": on_other_key, "cancel": on_cancel}
        self._system = system or MacEvents()
        self._machine = _chord(keys)
        self._new_machine: ChordMachine | None = None
        self._recording = False
        self._cancelled = False  # one cancel per recording
        self._down: set[int] = set()
        self._swallowed: set[int] = set()  # their key-up must not reach other programs either
        self._modifier_tap = self._key_tap = None
        self._keys_on = False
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
        self._system.wake()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(2)

    def set_keys(self, keys: list[str]) -> None:
        self._new_machine = _chord(keys)
        self._system.wake()

    def set_recording(self, active: bool) -> None:
        if active and not self._recording:
            self._cancelled = False
        self._recording = active
        self._system.wake()

    # --- listener thread ---

    def _run(self, stop: threading.Event) -> None:
        next_probe = 0.0
        try:
            while not stop.is_set():
                with self._system.memory_pool():
                    if time.monotonic() >= next_probe:
                        self._keep_taps()
                        next_probe = time.monotonic() + (PROBE_SECONDS if self._modifier_tap else RETRY_SECONDS)
                    self._sync()
                    if self._modifier_tap:
                        self._system.run(0.1)
                    else:
                        stop.wait(0.1)
        except Exception:
            log.exception("hotkey listener failed")
        finally:
            self._close_taps()
            self._release_if_held()

    def _keep_taps(self) -> None:
        """Opens the taps once that is allowed, and closes them when the permission is taken away: a tap left
        behind without permission can block the keyboard."""
        allowed = self._system.allowed()
        if self._modifier_tap and not allowed:
            log.warning("keyboard permission was taken away")
            self._close_taps()
            self._release_if_held()
        elif allowed and not self._modifier_tap:
            modifiers = self._system.open((FLAGS,), self._handle)
            keys = self._system.open((DOWN, UP), self._handle) if modifiers else None
            if not keys:
                if modifiers:
                    self._system.close(modifiers)
                return
            self._system.enable(keys, False)
            self._modifier_tap, self._key_tap, self._keys_on = modifiers, keys, False
            log.info("listening for the hotkey")

    def _close_taps(self) -> None:
        for tap in (self._modifier_tap, self._key_tap):
            if tap:
                self._system.close(tap)
        self._modifier_tap = self._key_tap = None
        self._keys_on = False
        self._down.clear()
        self._swallowed.clear()

    def _sync(self) -> None:
        if self._new_machine:
            self._release_if_held()
            self._machine, self._new_machine = self._new_machine, None
        wanted = bool(self._machine.held or self._recording or self._swallowed or self._machine.vks - _MODIFIERS)
        if self._key_tap and wanted != self._keys_on:
            self._system.enable(self._key_tap, wanted)
            self._keys_on = wanted
            if not wanted:
                self._down &= _MODIFIERS  # their key-up will not be seen any more

    def _handle(self, kind: str, code: int = 0, flags: int = 0, repeat: bool = False) -> bool:
        """One event, not made by ourselves. True: keep it from other programs."""
        if kind == TAP_WAS_OFF:  # macOS switched the tap off for a moment, so something may have been missed
            for tap, on in ((self._modifier_tap, True), (self._key_tap, self._keys_on)):
                if tap and on:
                    self._system.enable(tap, True)
            kind, code, flags = FLAGS, 0, self._system.flags()
            self._down &= _MODIFIERS
        swallow = False
        if kind == FLAGS:
            self._down = (self._down - _MODIFIERS) | self._modifiers(code, flags)
        elif kind == UP:
            self._down.discard(code)
            swallow = code in self._swallowed
            self._swallowed.discard(code)
        elif repeat:
            return code in self._swallowed
        elif code == _ESC:
            if self._recording:
                self._swallowed.add(code)
                if not self._cancelled:
                    self._cancelled = True
                    self._fire("cancel")
            return self._recording
        else:
            self._down.add(code)
        for event in self._machine.step(self._down.__contains__):
            self._fire(event)
        if kind == DOWN and self._machine.held and code in self._machine.vks:
            self._swallowed.add(code)
            swallow = True
        self._sync()
        return swallow

    def _modifiers(self, code: int, flags: int) -> set[int]:
        down = set()
        for flag, left_flag, left, right_flag, right in _SIDES:
            if not flags & flag:
                continue
            if flags & (left_flag | right_flag):
                down |= {key for bit, key in ((left_flag, left), (right_flag, right)) if flags & bit}
            else:  # some virtual keyboards do not say which side it is
                down |= {key for key in (left, right) if key == code or key in self._down}
        # Arrow and F keys carry this flag as well, so believe it only for the Fn key itself.
        if flags & _FN_FLAG and (code == _FN or _FN in self._down):
            down.add(_FN)
        return down

    def _release_if_held(self) -> None:
        if self._machine.held:
            self._machine.held = False
            self._fire("release")

    def _fire(self, event: str) -> None:
        try:
            self._callbacks[event]()
        except Exception:
            log.exception("hotkey callback %r failed", event)


class MacEvents:
    """The macOS side of the listener."""

    def __init__(self):
        import objc
        import Quartz

        from . import permissions
        from .inject_mac import OUR_EVENT

        self._q, self._permissions, self._ours = Quartz, permissions, OUR_EVENT
        self.memory_pool = objc.autorelease_pool
        self._loop = None
        self._sources = {}
        self._kinds = {
            Quartz.kCGEventFlagsChanged: FLAGS, Quartz.kCGEventKeyDown: DOWN, Quartz.kCGEventKeyUp: UP,
            Quartz.kCGEventOtherMouseDown: DOWN, Quartz.kCGEventOtherMouseUp: UP,
        }
        self._off = (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput)

    def allowed(self) -> bool:
        if not self._permissions.trusted():
            return False
        # The answer above can stay "yes" after the permission is gone; only creating a tap tells the truth.
        probe = self._create(1 << self._q.kCGEventFlagsChanged, lambda proxy, kind, event, info: event)
        if probe is None:
            return False
        self._q.CFMachPortInvalidate(probe)
        return True

    def _create(self, mask: int, callback):
        q = self._q
        return q.CGEventTapCreate(q.kCGSessionEventTap, q.kCGHeadInsertEventTap, q.kCGEventTapOptionDefault, mask,
                                  callback, None)

    def open(self, kinds: tuple[str, ...], handler):
        q = self._q

        def callback(proxy, kind, event, info):
            try:
                kind &= 0xFFFFFFFF
                if kind in self._off:
                    handler(TAP_WAS_OFF)
                    return event
                if q.CGEventGetIntegerValueField(event, q.kCGEventSourceUserData) == self._ours:
                    return event
                if kind in (q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp):
                    code, repeat = 1000 + q.CGEventGetIntegerValueField(event, q.kCGMouseEventButtonNumber), False
                else:
                    code = q.CGEventGetIntegerValueField(event, q.kCGKeyboardEventKeycode)
                    repeat = bool(q.CGEventGetIntegerValueField(event, q.kCGKeyboardEventAutorepeat))
                return None if handler(self._kinds[kind], code, q.CGEventGetFlags(event), repeat) else event
            except Exception:  # never lose the user's key presses to a mistake of ours
                log.exception("event tap failed")
                return event

        mask = sum(1 << number for number, kind in self._kinds.items() if kind in kinds)
        tap = self._create(mask, callback)
        if tap is None:
            return None
        self._loop = q.CFRunLoopGetCurrent()
        source = q.CFMachPortCreateRunLoopSource(None, tap, 0)
        q.CFRunLoopAddSource(self._loop, source, q.kCFRunLoopDefaultMode)
        q.CGEventTapEnable(tap, True)
        self._sources[id(tap)] = (source, callback)
        return tap

    def enable(self, tap, on: bool) -> None:
        self._q.CGEventTapEnable(tap, on)

    def close(self, tap) -> None:
        self._q.CGEventTapEnable(tap, False)
        self._q.CFMachPortInvalidate(tap)  # also takes its source out of the run loop
        self._sources.pop(id(tap), None)

    def flags(self) -> int:
        return self._q.CGEventSourceFlagsState(self._q.kCGEventSourceStateCombinedSessionState)

    def run(self, seconds: float) -> None:
        """Deliver events for up to `seconds`, or until wake()."""
        self._q.CFRunLoopRunInMode(self._q.kCFRunLoopDefaultMode, seconds, False)

    def wake(self) -> None:
        if self._loop is not None:
            self._q.CFRunLoopStop(self._loop)
