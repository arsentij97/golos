"""The macOS platform code. The logic runs on every system with fakes; the last part needs a real Mac."""
import contextlib
import os
import plistlib
import sys
from types import SimpleNamespace

import pytest

from golos import audio_mac, hotkey_mac, inject_mac, permissions
from golos.hotkey_mac import DOWN, FLAGS, KEY_NAMES, TAP_WAS_OFF, UP, HotkeyListener
from golos.ui import autostart_mac

ROPT, LOPT, LCTRL, FN = 61, 58, 59, 63
ESC, KEY_A, F9 = 53, 0, 101
FLAG = {LCTRL: 0x40001, 56: 0x20002, 55: 0x100008, LOPT: 0x80020, ROPT: 0x80040, FN: 1 << 23}


class FakeSystem:
    def __init__(self):
        self.permitted, self.taps, self.now_flags = True, {}, 0

    memory_pool = staticmethod(contextlib.nullcontext)

    def allowed(self): return self.permitted
    def open(self, kinds, handler):
        self.taps[kinds] = True
        return kinds
    def enable(self, tap, on): self.taps[tap] = on
    def close(self, tap): del self.taps[tap]
    def flags(self): return self.now_flags
    def run(self, seconds): pass
    def wake(self): pass


class Rig:
    def __init__(self, *keys):
        self.events, self.system, self.held = [], FakeSystem(), set()
        self.listener = HotkeyListener(
            list(keys), *(lambda name=name: self.events.append(name) for name in ("press", "release", "cancel", "other")),
            system=self.system)
        self.listener._keep_taps()
        self.listener._sync()

    @property
    def sees_keys(self):
        return self.system.taps[DOWN, UP]

    def take(self):
        events, self.events[:] = list(self.events), []
        return events

    def modifier(self, code):
        """Press or let go of one modifier key."""
        self.held ^= {code}
        flags = 0
        for key in self.held:
            flags |= FLAG[key]
        assert self.listener._handle(FLAGS, code, flags) is False  # never kept from other programs
        return self.take()

    def key(self, kind, code, repeat=False):
        swallowed = self.listener._handle(kind, code, 0, repeat) if self.sees_keys else False
        return swallowed, self.take()

    def record(self, on):
        self.listener.set_recording(on)
        self.listener._sync()


def test_every_key_has_a_label():
    assert KEY_NAMES.keys() == hotkey_mac._CODES.keys()


def test_hold_and_double_tap():
    r = Rig("roption")
    assert not r.sees_keys  # typing does not pass through us
    for _ in range(2):
        assert r.modifier(ROPT) == ["press"]
        assert r.sees_keys
        assert r.modifier(ROPT) == ["release"]
        assert not r.sees_keys


def test_only_the_chosen_side():
    r = Rig("roption")
    assert r.modifier(LOPT) == []
    assert r.modifier(ROPT) == []  # with the left one held it is not our key
    assert r.modifier(LOPT) == []
    r.modifier(ROPT)
    assert r.modifier(ROPT) == ["press"]


def test_keyboard_that_does_not_tell_sides():
    r = Rig("roption")
    r.listener._handle(FLAGS, ROPT, 0x80000)
    assert r.take() == ["press"]
    r.listener._handle(FLAGS, ROPT, 0)
    assert r.take() == ["release"]


def test_chord_with_extra_modifier():
    r = Rig("ctrl", "option")
    assert r.modifier(LCTRL) == []
    assert r.modifier(ROPT) == ["press"]
    assert r.modifier(56) == ["other"]
    assert r.modifier(LCTRL) == ["release"]


def test_typing_a_special_character_is_other_key():
    r = Rig("roption")
    r.modifier(ROPT)
    assert r.key(DOWN, 7, repeat=True) == (False, [])  # a letter still held from before
    assert r.key(DOWN, KEY_A) == (False, ["other"])
    assert r.key(UP, KEY_A) == (False, [])
    assert r.modifier(ROPT) == ["release"]


def test_esc_only_while_recording():
    r = Rig("roption")
    assert r.key(DOWN, ESC) == (False, [])
    r.record(True)
    assert r.sees_keys
    assert r.key(DOWN, ESC) == (True, ["cancel"])
    assert r.key(DOWN, ESC, repeat=True) == (True, [])
    r.record(False)
    assert r.key(UP, ESC) == (True, [])  # the other program must not see half of the key press
    assert not r.sees_keys
    r.record(True)
    assert r.key(DOWN, ESC) == (True, ["cancel"])


def test_typing_while_recording_hands_free():
    r = Rig("roption")
    r.record(True)
    assert r.key(DOWN, KEY_A) == (False, [])
    assert r.modifier(ROPT) == ["press"]


def test_function_key_is_hidden_and_works_with_fn():
    r = Rig("f9")
    assert r.sees_keys
    assert r.modifier(FN) == []
    assert r.key(DOWN, F9) == (True, ["press"])
    assert r.key(DOWN, F9, repeat=True) == (True, [])
    assert r.key(UP, F9) == (True, ["release"])
    assert r.key(DOWN, KEY_A) == (False, [])


def test_fn_as_hotkey_is_not_triggered_by_arrows():
    r = Rig("fn")
    r.listener._handle(FLAGS, 56, (1 << 23) | FLAG[56])
    assert r.take() == []
    r.listener._handle(FLAGS, 56, 0)
    assert r.modifier(FN) == ["press"]
    assert r.modifier(FN) == ["release"]


def test_tap_switched_off_by_macos():
    r = Rig("roption")
    r.modifier(ROPT)
    r.system.taps[FLAGS,] = False
    r.listener._handle(TAP_WAS_OFF)  # the key went up meanwhile
    assert r.system.taps[FLAGS,] and r.take() == ["release"]


def test_permission_comes_and_goes():
    r = Rig("roption")
    r.modifier(ROPT)
    r.system.permitted = False
    r.listener._keep_taps()
    assert r.system.taps == {} and r.take() == ["release"]
    r.system.permitted = True
    r.listener._keep_taps()
    r.held.clear()
    assert r.modifier(ROPT) == ["press"]


def test_new_keys_and_bad_keys():
    r = Rig("roption")
    r.modifier(ROPT)
    r.listener.set_keys(["f9"])
    r.listener._sync()
    assert r.take() == ["release"] and r.sees_keys
    for keys in ([], ["ralt"]):
        with pytest.raises(ValueError):
            r.listener.set_keys(keys)


def test_thread_starts_and_stops():
    listener = HotkeyListener(["roption"], *[lambda: None] * 4, system=FakeSystem())
    for _ in range(2):
        listener.start()
        listener.stop()
        assert not listener._thread.is_alive()


# ---- paste ---------------------------------------------------------------------------------------------


@pytest.fixture
def mac(monkeypatch):
    f = SimpleNamespace(
        memory_pool=contextlib.nullcontext, can_control=lambda: f.permitted, modifiers_down=lambda: f.modifiers,
        secure_input=lambda: f.secure, frontmost=lambda: (f.app, "Telegram"), change_count=lambda: f.count,
        read=lambda: f.readable and [dict(i) for i in f.board], permitted=True, modifiers=False, secure=False, app=5,
        count=1, board=[{"public.png": b"img", "public.tiff": b"t"}, {"public.file-url": b"file:///a"}], readable=True,
        pressed=[], on_paste=lambda: None)

    def write(items):
        f.board, f.count = items, f.count + 1
        return f.count

    def press(key, command=False):
        f.pressed.append((key, command, [dict(i) for i in f.board]))
        f.on_paste()

    f.write, f.press = write, press
    monkeypatch.setattr(inject_mac, "_mac", f)
    for name, value in (("MODIFIER_WAIT", 0), ("RESTORE_DELAY", 0), ("ENTER_DELAY", 0), ("_last_paste", (0, -1e9)),
                        ("_restorer", None)):
        monkeypatch.setattr(inject_mac, name, value)
    return f


def paste(text):
    ok = inject_mac.insert_text(text)
    inject_mac.wait_for_restore()
    return ok


def test_paste_and_restore(mac):
    before = [dict(i) for i in mac.board]
    assert paste("Привет\r\nмир 🙂")
    (key, command, board), = mac.pressed
    assert (key, command) == (9, True)
    assert board == [{"public.utf8-plain-text": "Привет\nмир 🙂".encode(), **dict.fromkeys(inject_mac._MARKS, b"")}]
    assert mac.board[0].pop("org.nspasteboard.TransientType") == b"" and mac.board == before
    inject_mac.press_enter()
    assert mac.pressed[-1][:2] == (36, False)


def test_keeps_what_the_user_copied_meanwhile(mac):
    mac.on_paste = lambda: mac.write([{"public.utf8-plain-text": b"new"}])
    assert paste("текст")
    assert mac.board == [{"public.utf8-plain-text": b"new"}]


@pytest.mark.parametrize("change", [{"permitted": False}, {"secure": True}, {"app": 0}, {"modifiers": True}])
def test_not_sent_and_pasteboard_untouched(mac, change):
    vars(mac).update(change)
    assert paste("текст") is False
    assert mac.pressed == [] and mac.count == 1
    inject_mac.press_enter()
    assert mac.pressed == []


def test_unreadable_pasteboard_is_not_erased(mac):
    mac.readable = None
    assert paste("текст")
    assert mac.board[0]["public.utf8-plain-text"] == "текст".encode()


def test_no_enter_in_another_program(mac):
    assert paste("текст")
    mac.app = 6
    inject_mac.press_enter()
    assert len(mac.pressed) == 1


def test_names():
    assert inject_mac.insert_text("") is True


# ---- permissions, microphone, start at login -------------------------------------------------------------


@pytest.mark.parametrize("version, trusted, posting, granted, restart", [
    ((15, 6), True, False, True, False), ((27, 2), False, False, False, False),
    ((27, 3), True, False, False, True), ((27, 3), True, True, True, False), ((27, 3), False, True, False, False)])
def test_control_permission(monkeypatch, version, trusted, posting, granted, restart):
    monkeypatch.setattr(permissions.sys, "platform", "darwin")
    monkeypatch.setattr(permissions, "_macos", lambda: version)
    monkeypatch.setattr(permissions, "_services", lambda: SimpleNamespace(AXIsProcessTrusted=lambda: trusted))
    monkeypatch.setattr(permissions, "_quartz", lambda: SimpleNamespace(CGPreflightPostEventAccess=lambda: posting))
    monkeypatch.setattr(permissions, "microphone_state", lambda: permissions.GRANTED)
    assert permissions.permissions() == {"microphone": True, "accessibility": granted}
    assert permissions.restart_needed() is restart
    assert ("Override System Protections" in permissions.permission_help("accessibility")) == (version >= (27, 3))


@pytest.mark.skipif(sys.platform == "darwin", reason="for the other systems")
def test_nothing_to_allow_elsewhere():
    assert all(permissions.permissions().values())
    assert permissions.permission_help("microphone") == "" and not permissions.restart_needed()


def test_microphone_must_be_allowed(monkeypatch):
    asked = []
    monkeypatch.setattr(permissions, "request_microphone", lambda: asked.append(1))
    for state, message in ((permissions.NOT_ASKED, "Разрешите"), (permissions.DENIED, "Нет доступа")):
        monkeypatch.setattr(permissions, "microphone_state", lambda state=state: state)
        with pytest.raises(RuntimeError, match=message):
            audio_mac.check_access()
    assert asked == [1]
    monkeypatch.setattr(permissions, "microphone_state", lambda: permissions.GRANTED)
    audio_mac.check_access()


def test_launch_agent(monkeypatch, tmp_path):
    app = tmp_path / "Golos.app"
    monkeypatch.setenv("GOLOS_APP", str(app))
    monkeypatch.setattr(autostart_mac, "_PLIST", tmp_path / "agents" / "x.plist")
    with pytest.raises(OSError):
        autostart_mac.set_autostart(True)
    program = app / "Contents" / "MacOS" / "Golos"
    program.parent.mkdir(parents=True)
    program.touch()
    assert not autostart_mac.autostart_enabled()
    autostart_mac.set_autostart(True)
    assert autostart_mac.autostart_enabled()
    assert plistlib.loads(autostart_mac._PLIST.read_bytes())["ProgramArguments"] == [str(program)]
    autostart_mac.set_autostart(False)
    autostart_mac.set_autostart(False)
    assert not autostart_mac.autostart_enabled()


# ---- a real Mac ------------------------------------------------------------------------------------------

on_mac = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")


@on_mac
def test_real_frameworks():
    system = hotkey_mac.MacEvents()
    assert isinstance(system.allowed(), bool) and isinstance(system.flags(), int)
    with system.memory_pool():
        assert isinstance(inject_mac.foreground_app(), str)
    real = inject_mac._system()
    assert isinstance(real.secure_input(), bool) and isinstance(real.modifiers_down(), bool)
    for name in ("CGEventSourceCreate", "CGEventCreateKeyboardEvent", "CGEventSetFlags", "CGEventPost",
                 "CGEventSetIntegerValueField", "CGEventSourceSetLocalEventsSuppressionInterval", "CFRunLoopStop",
                 "CFRunLoopRunInMode", "CFMachPortInvalidate", "CGRequestPostEventAccess"):
        assert callable(getattr(real._q, name))
    assert permissions.permissions().keys() == {"microphone", "accessibility"}
    assert permissions._macos() >= (14, 0)
    assert permissions._services().kAXTrustedCheckOptionPrompt
    assert audio_mac.device_fingerprint() == audio_mac.device_fingerprint()


@on_mac
def test_real_listener_thread():
    listener = HotkeyListener(["roption"], *[lambda: None] * 4)
    listener.start()
    listener.set_recording(True)
    listener.stop()
    assert not listener._thread.is_alive()


@on_mac
@pytest.mark.desktop
@pytest.mark.skipif(not os.environ.get("GOLOS_DESKTOP_TESTS"), reason="set GOLOS_DESKTOP_TESTS=1")
def test_real_pasteboard():
    real = inject_mac._system()
    with real.memory_pool():
        original = real.read()
        items = [{"public.utf8-plain-text": "Привет 🙂".encode(), "org.nspasteboard.TransientType": b""},
                 {"public.png": bytes(range(256))}]
        count = real.write(items)
        try:
            assert count and real.change_count() == count
            back = real.read()
            assert len(back) == 2 and items[0].items() <= back[0].items() and items[1].items() <= back[1].items()
        finally:
            real.write(original or [])
