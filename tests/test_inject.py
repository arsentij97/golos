"""The @desktop tests open a small window, really press keys and use the real clipboard (putting it back).
They only run with GOLOS_DESKTOP_TESTS=1, and never send a key unless their own window is in front."""
import os
import sys
import time
from types import SimpleNamespace

import pytest

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from golos import inject_win as inject

PNG_LIKE = b"\x89PNG" + bytes(range(256))


@pytest.fixture
def fake(monkeypatch):
    """A fake desktop: one window (7), one clipboard, no real keys."""
    f = SimpleNamespace(foreground=7, owner=0, clipboard=[(13, b"old"), (49999, PNG_LIKE)], keys=[], history=[],
                        openable=True, modifiers_up=True, accepts=True, accepted=True, on_paste=lambda: None)

    class Clipboard:
        def __init__(self, hwnd): self.hwnd = hwnd
        def __enter__(self): return f.openable
        def __exit__(self, *_): pass

    def write(items):
        f.clipboard, f.owner = list(items), 99
        f.history.append(list(items))
        return True

    def send(*keys, guard=True):
        f.keys.append((keys, list(f.clipboard)))
        f.on_paste()
        return f.accepted

    monkeypatch.setattr(inject, "user32", SimpleNamespace(
        GetForegroundWindow=lambda: f.foreground, CreateWindowExW=lambda *a: 99, DestroyWindow=lambda h: 1,
        GetClipboardOwner=lambda: f.owner, SendMessageTimeoutW=lambda *a: 1))
    monkeypatch.setattr(inject, "_Clipboard", Clipboard)
    monkeypatch.setattr(inject, "_read_clipboard", lambda: list(f.clipboard))
    monkeypatch.setattr(inject, "_write_clipboard", write)
    monkeypatch.setattr(inject, "_wait_modifiers_released", lambda t: f.modifiers_up)
    monkeypatch.setattr(inject, "_accepts_input", lambda h: f.accepts)
    monkeypatch.setattr(inject, "_window_pid", lambda h: 1)
    monkeypatch.setattr(inject, "_process_name", lambda pid: "notepad.exe")
    monkeypatch.setattr(inject, "send_keys", send)
    monkeypatch.setattr(inject, "_pump_messages", lambda s: None)
    monkeypatch.setattr(inject, "ENTER_DELAY", 0.0)
    monkeypatch.setattr(inject, "_last_paste", (0, -1e9))
    return f


def paste(text):
    ok = inject.insert_text(text)
    if inject._restorer:
        inject._restorer.join()
    return ok


CTRL_V = ((0x11, True), (0x56, True), (0x56, False), (0x11, False))


def test_pastes_and_restores(fake):
    assert paste("Привет\nмир 🙂")
    (keys, during), = fake.keys
    assert keys == CTRL_V
    assert during[0] == (13, "Привет\r\nмир 🙂\0".encode("utf-16-le"))
    assert during[1:] == inject._PRIVATE_MARKS and all(data == bytes(4) for _, data in during[1:])
    assert fake.clipboard[:2] == [(13, b"old"), (49999, PNG_LIKE)]


def test_keeps_what_the_user_copied_meanwhile(fake):
    def user_copies():
        fake.clipboard, fake.owner = [(13, b"new")], 55
    fake.on_paste = user_copies
    assert paste("текст")
    assert fake.clipboard == [(13, b"new")]


def test_empty_clipboard_stays_empty(fake):
    fake.clipboard = []
    assert paste("текст")
    assert fake.clipboard == []


@pytest.mark.parametrize("change", [
    {"modifiers_up": False}, {"accepts": False}, {"foreground": 0}, {"openable": False}])
def test_not_sent_and_clipboard_untouched(fake, change):
    vars(fake).update(change)
    assert paste("текст") is False
    assert fake.keys == [] and fake.history == []


def test_windows_refuses_keys(fake):
    fake.accepted = False
    assert paste("текст") is False
    assert fake.clipboard[0] == (13, b"old")


def test_terminal_uses_shift_insert(fake, monkeypatch):
    monkeypatch.setattr(inject, "_process_name", lambda pid: "mintty.exe")
    assert paste("ls")
    assert fake.keys[0][0] == ((0x10, True), (0x2D, True), (0x2D, False), (0x10, False))


def test_nothing_to_insert(fake):
    assert paste("") is True
    assert fake.keys == []


def test_enter_after_paste(fake):
    paste("текст")
    inject.press_enter()
    assert [k for k, _ in fake.keys] == [CTRL_V, ((0x0D, True), (0x0D, False))]


def test_no_enter_in_another_window(fake):
    paste("текст")
    fake.foreground = 8
    inject.press_enter()
    assert len(fake.keys) == 1


def test_enter_alone(fake):
    inject.press_enter()
    assert len(fake.keys) == 1


def test_integrity_and_names_of_real_processes():
    assert inject._integrity(os.getpid()) in (0x1000, 0x2000, 0x3000)
    assert inject._process_name(os.getpid()).lower().startswith("python")
    assert inject._integrity(4) is None or inject._integrity(4) >= 0x4000  # the System process
    assert isinstance(inject.foreground_app(), str)


# --- for real --------------------------------------------------------------------------------------

desktop = [pytest.mark.desktop,
           pytest.mark.skipif(not os.environ.get("GOLOS_DESKTOP_TESTS"), reason="set GOLOS_DESKTOP_TESTS=1")]
u32 = inject.user32


@pytest.fixture
def window(monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QPlainTextEdit

    app = QApplication.instance() or QApplication([])

    class Edit(QPlainTextEdit):
        def __init__(self):
            super().__init__()
            self.pressed = []

        def keyPressEvent(self, event):
            self.pressed.append(event.key())
            super().keyPressEvent(event)

    edit = Edit()
    edit.setWindowFlag(Qt.WindowStaysOnTopHint)
    edit.setWindowTitle("Golos: проверка, 5 секунд")
    edit.resize(420, 140)
    edit.show()
    hwnd = int(edit.winId())

    def pump(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.005)

    edit.pump = pump
    edit.is_front = lambda: u32.GetForegroundWindow() == hwnd
    edit.raise_()
    edit.activateWindow()
    pump(0.4)
    if not edit.is_front():
        edit.close()
        pytest.skip("Windows did not bring the test window to the front")

    real_send = inject.send_keys

    def guarded(*keys, **kw):
        releases_only = not any(down for _, down in keys)
        return real_send(*keys, **kw) if releases_only or edit.is_front() else False

    monkeypatch.setattr(inject, "send_keys", guarded)
    monkeypatch.setattr("golos.hotkey_win.send_keys", guarded)
    edit.send = guarded
    yield edit
    edit.close()
    pump(0.05)


def _snapshot():
    """Clipboard contents without our own marks. Compare only; never show it."""
    with inject._Clipboard(None) as ok:
        assert ok
        marks = {fmt for fmt, _ in inject._PRIVATE_MARKS}
        return {fmt: data for fmt, data in inject._read_clipboard() if fmt not in marks}


@pytest.mark.usefixtures("window")
class TestDesktop:
    pytestmark = desktop

    def test_paste_enter_and_clipboard(self, window):
        before = _snapshot()
        text = "Привет, мир! 🙂👨‍👩‍👧\nвторая строка: deploy на прод\n\tтретья"
        assert inject.insert_text(text)
        inject.press_enter()
        window.pump(0.3)
        inject._restorer.join()
        assert window.toPlainText() == text + "\n"
        same = before == _snapshot()
        assert same, "clipboard was not restored"

    def test_image_files_and_user_copy(self, window):
        """Put an image plus a file list on the clipboard, paste over it, then copy something ourselves."""
        original = _snapshot()
        hwnd = int(window.winId())
        dib = (40).to_bytes(4, "little") + b"\2\0\0\0\2\0\0\0\1\0\x20\0" + bytes(24) + bytes(range(16))
        files = (20).to_bytes(4, "little") + bytes(12) + b"\1\0\0\0" + "C:\\Windows\\win.ini\0\0".encode("utf-16-le")
        try:
            with inject._Clipboard(hwnd) as ok:
                assert ok and inject._write_clipboard([(8, dib), (15, files), *inject._PRIVATE_MARKS])
            assert inject.insert_text("раз ")
            window.pump(0.2)
            inject._restorer.join()
            now = _snapshot()
            restored = now.get(8, b"")[:len(dib)] == dib and now.get(15, b"")[:len(files)] == files
            assert restored

            assert inject.insert_text("два")
            window.pump(0.2)
            with inject._Clipboard(hwnd) as ok:
                assert ok and inject._write_clipboard([(13, inject._encode_text("новое")), *inject._PRIVATE_MARKS])
            inject._restorer.join()
            kept = _snapshot().get(13, b"").startswith("новое".encode("utf-16-le"))
            assert kept
            assert window.toPlainText() == "раз два"
        finally:
            with inject._Clipboard(hwnd) as ok:
                if ok and u32.GetClipboardOwner() in (hwnd, None):  # unless the user copied something just now
                    inject._write_clipboard([*original.items(), *inject._PRIVATE_MARKS])

    def test_russian_layout(self, window):
        import ctypes
        layouts = (ctypes.c_void_p * 16)()
        u32.GetKeyboardLayoutList.argtypes = [ctypes.c_int, ctypes.c_void_p]
        u32.ActivateKeyboardLayout.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        u32.ActivateKeyboardLayout.restype = ctypes.c_void_p
        n = u32.GetKeyboardLayoutList(16, layouts)
        russian = next((h for h in layouts[:n] if (h or 0) & 0xFFFF == 0x0419), None)
        if russian is None:
            pytest.skip("no Russian keyboard layout installed")
        previous = u32.ActivateKeyboardLayout(russian, 0)
        try:
            window.pump(0.1)
            assert inject.insert_text("ёж")
            window.pump(0.2)
            assert window.toPlainText() == "ёж"
        finally:
            u32.ActivateKeyboardLayout(previous, 0)

    def test_hotkeys(self, window):
        from golos.hotkey_win import HotkeyListener
        CTRL, WIN, ESC, F9, CAPS = 0xA2, 0x5B, 0x1B, 0x78, 0x14
        events = []
        listener = HotkeyListener(["ctrl", "win"], *(
            lambda name=name: events.append(name) for name in ("press", "release", "cancel", "other")))
        listener.start()
        try:
            # Holding Win makes the keyboard repeat it, so do that too.
            try:
                window.send((CTRL, True), guard=False)
                for _ in range(8):
                    window.send((WIN, True), guard=False)
                    window.pump(0.03)
            finally:
                window.send((WIN, False), (CTRL, False), guard=False)
            window.pump(0.6)
            assert window.is_front(), "the Start menu opened"
            assert events == ["press", "release"]

            events.clear()
            window.pressed.clear()
            listener.set_recording(True)
            window.pump(0.1)
            window.send((ESC, True), (ESC, False), guard=False)
            window.pump(0.1)
            listener.set_recording(False)
            assert events == ["cancel"] and window.pressed == []

            events.clear()
            listener.set_keys(["f9"])
            window.pump(0.05)
            window.send((F9, True), guard=False)
            window.pump(0.08)
            window.send((F9, False), guard=False)
            window.pump(0.08)
            assert events == ["press", "release"] and window.pressed == []

            events.clear()
            listener.set_keys(["capslock"])
            window.pump(0.05)
            caps_before = u32.GetKeyState(CAPS) & 1
            window.send((CAPS, True), guard=False)
            window.pump(0.08)
            window.send((CAPS, False), guard=False)
            window.pump(0.2)
            assert events == ["press", "release"]
            assert u32.GetKeyState(CAPS) & 1 == caps_before
        finally:
            listener.stop()
