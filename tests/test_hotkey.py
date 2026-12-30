import sys

import pytest

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from golos.hotkey_win import KEY_NAMES, _VKS, HotkeyListener

LCTRL, RCTRL, LSHIFT, LWIN, RALT = 0xA2, 0xA3, 0xA0, 0x5B, 0xA5
ESC, LEFT, F9, CAPS, V = 0x1B, 0x25, 0x78, 0x14, 0x56


class FakeKeys:
    def __init__(self):
        self.down, self.registered, self.sent = set(), {}, []
        self.injecting, self.esc_taken = False, False

    def is_down(self, vk):
        return vk in self.down

    def register(self, hotkey_id, modifiers, vk):
        if self.esc_taken and vk == ESC:
            return False
        self.registered[hotkey_id] = (modifiers, vk)
        return True

    def unregister(self, hotkey_id):
        del self.registered[hotkey_id]

    def is_injecting(self):
        return self.injecting

    def mask_menu(self):
        self.sent.append("mask")

    def tap_capslock(self):
        self.sent.append("caps")


class Rig:
    def __init__(self, *keys):
        self.events, self.win = [], FakeKeys()
        self.listener = HotkeyListener(
            list(keys), *(lambda name=name: self.events.append(name) for name in ("press", "release", "cancel", "other")),
            win32=self.win,
        )
        self.listener._grab_main_key()

    def keys(self, *down, ids=()):
        """Hold exactly these keys for a few polls; returns the events that caused."""
        self.win.down = set(down)
        self.events.clear()
        self.listener.tick(list(ids))
        self.listener.tick()
        self.listener.tick()
        return list(self.events)


def test_every_key_has_a_label():
    assert KEY_NAMES.keys() == _VKS.keys()


def test_chord_fires_once_and_releases_on_first_key_up():
    r = Rig("ctrl", "win")
    assert r.keys(LCTRL) == []
    assert r.keys(LCTRL, LWIN) == ["press"]
    assert r.keys(LCTRL) == ["release"]
    assert r.keys() == []
    assert r.keys(RCTRL, LWIN) == ["press"]
    assert r.keys() == ["release"]


def test_one_sided_key():
    r = Rig("rctrl")
    assert r.keys(LCTRL) == []
    assert r.keys(RCTRL) == ["press"]


def test_right_alt_as_altgr():
    assert Rig("ralt").keys(RALT, LCTRL) == ["press"]


def test_other_key_once_per_hold():
    r = Rig("ctrl", "win")
    r.keys(LCTRL, LWIN)
    assert r.keys(LCTRL, LWIN, LEFT) == ["other"]
    assert r.keys(LCTRL, LWIN) == []
    assert r.keys(LCTRL, LWIN, LEFT) == []
    assert r.keys() == ["release"]
    r.keys(LCTRL, LWIN)
    assert r.keys(LCTRL, LWIN, LEFT) == ["other"]


def test_letter_still_down_from_typing_is_not_other_key():
    r = Rig("ctrl", "win")
    assert r.keys(V, LCTRL, LWIN) == ["press"]
    assert r.keys(LCTRL, LWIN) == []
    assert r.keys(V, LCTRL, LWIN) == ["other"]


def test_extra_modifier():
    r = Rig("ctrl", "win")
    assert r.keys(LSHIFT, LCTRL, LWIN) == []
    assert r.keys(LCTRL, LWIN) == []  # Shift let go first: still not our chord
    r.keys()
    assert r.keys(LCTRL, LWIN) == ["press"]
    assert r.keys(LCTRL, LWIN, LSHIFT) == ["other"]


def test_menu_is_masked_only_when_needed():
    r = Rig("ctrl", "win")
    r.keys(LCTRL, LWIN)
    assert r.win.sent == ["mask"]
    r = Rig("rctrl")
    r.keys(RCTRL)
    assert r.win.sent == []


def test_capslock_state_is_undone():
    r = Rig("capslock")
    assert r.keys(CAPS) == ["press"]
    assert r.win.sent == []
    r.keys()
    assert r.win.sent == ["caps"]


def test_own_keystrokes_are_ignored():
    r = Rig("ctrl")
    r.win.injecting = True
    assert r.keys(LCTRL, V) == []
    r.win.injecting = False
    assert r.keys() == []


def test_esc_cancels_once_and_only_while_recording():
    r = Rig("ctrl", "win")
    assert r.keys(ESC) == []
    r.listener.set_recording(True)
    assert r.keys(ESC) == []  # was down before the recording began
    assert r.win.registered == {1: (0, ESC), 2: (2 | 8, ESC)}
    r.keys()
    assert r.keys(ESC, ids=[1]) == ["cancel"]
    r.keys()
    assert r.keys(ESC, ids=[1]) == []
    r.listener.set_recording(False)
    r.keys()
    assert r.win.registered == {}
    r.listener.set_recording(True)
    r.keys()
    assert r.keys(ids=[1]) == ["cancel"]  # too quick for polling, but the message arrived


def test_esc_during_hold_is_not_other_key():
    r = Rig("ctrl", "win")
    r.keys(LCTRL, LWIN)
    r.listener.set_recording(True)
    r.keys(LCTRL, LWIN)
    assert r.keys(LCTRL, LWIN, ESC) == ["cancel"]


def test_esc_taken_by_another_program():
    r = Rig("ctrl", "win")
    r.win.esc_taken = True
    r.listener.set_recording(True)
    r.keys()
    assert r.keys(ESC) == ["cancel"]
    r.listener.set_recording(False)
    r.keys()


def test_changing_keys_mid_hold_releases():
    r = Rig("ctrl", "win")
    r.keys(LCTRL, LWIN)
    r.listener.set_keys(["f9"])
    assert r.keys(LCTRL, LWIN) == ["release"]
    assert r.win.registered == {3: (0, F9)}
    assert r.keys(F9) == ["press"]
    r.listener.set_keys(["ctrl", "win"])
    r.keys()
    assert r.win.registered == {}


@pytest.mark.parametrize("keys, grabbed", [
    (["ctrl", "f9"], {3: (2, F9)}), (["ctrl", "pause"], {3: (2, 0x03)}), (["rctrl", "f9"], {}),
    (["mouse4"], {}), (["capslock"], {}),
])
def test_main_key_is_grabbed(keys, grabbed):
    assert Rig(*keys).win.registered == grabbed


def test_failing_callback_does_not_stop_the_listener():
    win, released = FakeKeys(), []
    listener = HotkeyListener(["ctrl"], lambda: 1 / 0, lambda: released.append(1), None, None, win32=win)
    win.down = {LCTRL}
    listener.tick()
    win.down = set()
    listener.tick()
    assert released == [1]


@pytest.mark.parametrize("keys", [[], ["nope"]])
def test_bad_keys(keys):
    with pytest.raises(ValueError):
        HotkeyListener(keys, None, None, None, None)
    with pytest.raises(ValueError):
        Rig("ctrl").listener.set_keys(keys)


def test_real_thread_starts_and_stops():
    listener = HotkeyListener(["f24"], *[lambda: None] * 4)
    listener.start()
    listener.set_recording(True)
    listener.stop()
    assert not listener._thread.is_alive()
    listener.start()
    listener.stop()
