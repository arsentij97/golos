import os
import sys
import types

if not os.environ.get("GOLOS_REAL_WINDOWS"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # no windows on the user's screen, own clipboard

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton, QSystemTrayIcon

from golos.config import Config
from golos.history import History
from golos.ui import autostart, overlay, widgets
from golos.ui.overlay import Overlay
from golos.ui.tray import Tray


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


# ---- autostart ---------------------------------------------------------------------------------------


class FakeRegistry:
    def __init__(self):
        self.values = {}

    def get(self, key, name):
        return self.values.get((key, name))

    def set(self, key, name, value):
        self.values[key, name] = value

    def delete(self, key, name):
        self.values.pop((key, name), None)


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    fake = FakeRegistry()
    monkeypatch.setattr(autostart, "_registry", fake)
    return fake


def test_autostart_on_and_off(registry):
    assert not autostart.autostart_enabled()
    autostart.set_autostart(True)
    assert autostart.autostart_enabled()
    value = registry.values[autostart._RUN, "Golos"]
    assert value.startswith('"') and value.endswith('\\Scripts\\pythonw.exe" -m golos')
    autostart.set_autostart(False)
    assert not autostart.autostart_enabled() and not registry.values


def test_autostart_respects_task_manager_switch(registry):
    autostart.set_autostart(True)
    registry.values[autostart._APPROVED, "Golos"] = b"\x03" + bytes(11)
    assert not autostart.autostart_enabled()
    autostart.set_autostart(True)
    assert autostart.autostart_enabled()


def test_autostart_of_another_copy_does_not_count(registry):
    registry.values[autostart._RUN, "Golos"] = r'"C:\old\pythonw.exe" -m golos'
    assert not autostart.autostart_enabled()


# ---- overlay -----------------------------------------------------------------------------------------


@pytest.fixture
def pill(app):
    o = Overlay()
    o.now = 100.0
    o._clock = lambda: o.now
    yield o
    o.set_state("hidden")


def run(o, seconds):
    for _ in range(round(seconds / 0.016)):
        o.now += 0.016
        if o._frames.isActive():
            o._advance()


def idle(o):
    return not o._frames.isActive() and not o._hold.isActive()


def test_no_timers_when_hidden(pill):
    assert idle(pill)
    for state in ("loading", "recording", "locked", "processing", "done", "error"):
        pill.set_state(state)
        assert pill.isVisible() and pill._frames.isActive()
        pill.set_state("hidden")
        assert not pill.isVisible() and idle(pill)
    pill.set_level(0.5)
    assert idle(pill)


def test_done_and_error_leave_by_themselves(pill):
    for state, seconds in (("done", 0.7), ("error", 4.0)):
        pill.set_state(state, "Ничего не услышал")
        assert pill._hold.interval() == seconds * 1000
        run(pill, 0.6)
        assert not pill._frames.isActive()  # a still picture costs nothing
        pill._hold.stop()
        pill._hold.timeout.emit()
        run(pill, 0.4)
        assert not pill.isVisible() and idle(pill)


def test_new_recording_cancels_a_fading_message(pill):
    pill.set_state("error", "Ошибка")
    pill._leave()
    run(pill, 0.1)
    pill.set_state("recording")
    run(pill, 1)
    assert pill.isVisible() and pill._opacity == 1.0 and not pill._hold.isActive()


def test_level_moves_bars_from_the_centre_and_sinks_without_input(pill):
    pill.set_state("recording")
    run(pill, 0.2)
    pill.set_level(1.0)
    run(pill, 0.064)
    assert pill._level_ago(0) > 0.7 > pill._level_ago(0.2)
    run(pill, 1.5)  # no more levels arrive
    assert pill._level_ago(0) < 0.05


def test_locked_buttons(pill):
    clicks = []
    pill.cancel_clicked.connect(lambda: clicks.append("cancel"))
    pill.stop_clicked.connect(lambda: clicks.append("stop"))
    pill.set_state("locked")
    run(pill, 1)
    spots = {name: rect.center().toPoint() for name, rect in pill._buttons().items()}
    for spot in (*spots.values(), QPoint(overlay.WIDTH // 2, overlay.HEIGHT // 2)):
        QTest.mouseClick(pill, Qt.MouseButton.LeftButton, pos=spot)
    assert clicks == ["cancel", "stop"]
    QTest.mousePress(pill, Qt.MouseButton.LeftButton, pos=spots["cancel"])  # change of mind: slide off, let go
    QTest.mouseRelease(pill, Qt.MouseButton.LeftButton, pos=spots["stop"])
    assert clicks == ["cancel", "stop"]
    pill.set_state("recording")
    QTest.mouseClick(pill, Qt.MouseButton.LeftButton, pos=spots["stop"])
    assert clicks == ["cancel", "stop"]


def test_unknown_state_is_an_error(pill):
    with pytest.raises(ValueError):
        pill.set_state("dancing")


class FakeScreen:
    def __init__(self, *rect):
        self.rect = QRect(*rect)

    def geometry(self):
        return self.rect


def test_screen_choice_and_position():
    main, left, scaled = FakeScreen(0, 0, 1920, 1080), FakeScreen(-1280, 200, 1280, 1024), FakeScreen(1920, 0, 1707, 960)
    screens = [main, left, scaled]
    assert overlay._find_screen((-1280, 200), screens, main) is left
    assert overlay._find_screen((1920, 0), screens, main) is scaled
    assert overlay._find_screen(None, screens, main) is main
    assert overlay._find_screen((5, 5), screens, main) is main
    area = QRect(-1280, 200, 1280, 976)
    place = overlay._place_on(area)
    assert area.contains(place) and abs(place.center().x() - area.center().x()) <= 1


@pytest.mark.desktop
@pytest.mark.skipif(not os.environ.get("GOLOS_REAL_WINDOWS"), reason="shows a real window; set GOLOS_REAL_WINDOWS=1")
def test_real_window_styles(app):
    o = Overlay()
    before = overlay._user32.GetForegroundWindow()
    try:
        for state in ("loading", "recording", "locked", "processing", "done", "error", "locked", "recording"):
            o.set_state(state)
            QTest.qWait(30)
            style = overlay._user32.GetWindowLongPtrW(int(o.winId()), overlay._GWL_EXSTYLE)
            for bit in (overlay._WS_EX_NOACTIVATE, overlay._WS_EX_TOOLWINDOW, overlay._WS_EX_TOPMOST,
                        overlay._WS_EX_LAYERED):
                assert style & bit
            assert not style & overlay._WS_EX_APPWINDOW
            assert bool(style & overlay._WS_EX_TRANSPARENT) == (state != "locked")
            assert overlay._user32.GetForegroundWindow() != int(o.winId())
    finally:
        o.set_state("hidden")
    assert before != int(o.winId())


# ---- hotkey picker -----------------------------------------------------------------------------------

LCTRL, RCTRL, LWIN, RALT, F8, ESC, LSHIFT = 0xA2, 0xA3, 0x5B, 0xA5, 0x77, 0x1B, 0xA0


@pytest.fixture
def picker(app, monkeypatch):
    names = {k: k.upper() for k in widgets._KEYS.values()}
    monkeypatch.setitem(sys.modules, "golos.hotkey", types.SimpleNamespace(KEY_NAMES=names))
    p = widgets.HotkeyPicker()
    p.set_keys(["ctrl", "win"])
    monkeypatch.setattr(p, "isActiveWindow", lambda: True)
    p.held = set()
    monkeypatch.setattr(widgets, "_held_keys", lambda: set(p.held))
    yield p
    p.stop_capture()


def press(p, *steps):
    p.button.click()
    for held in steps:
        p.held = set(held)
        p._check()


@pytest.mark.parametrize("steps, keys", [
    ([{RCTRL}, set()], ["rctrl"]),
    ([{LCTRL}, {LCTRL, F8}, {LCTRL}], ["ctrl", "f8"]),
    ([{LCTRL, RALT}, set()], ["ralt"]),  # AltGr
    ([{LCTRL}, {LCTRL, RALT}, set()], ["ctrl", "ralt"]),
    ([{LSHIFT}, set()], ["ctrl", "win"]),  # refused
    ([{F8, ESC}, set()], ["ctrl", "win"]),  # cancelled
])
def test_capture(picker, steps, keys):
    press(picker, *steps)
    assert picker.keys() == keys
    assert not picker._poll.isActive() and not picker._timeout.isActive() and not picker.button.capturing


def test_capture_ignores_keys_held_before_it_started(picker):
    picker.held = {F8}
    press(picker, {F8}, set(), {LCTRL, LWIN, F8}, set())
    assert picker.keys() == ["ctrl", "win", "f8"]


def test_capture_stops_when_the_window_loses_focus(picker, monkeypatch):
    seen = []
    picker.capturing.connect(seen.append)
    press(picker, set())
    monkeypatch.setattr(picker, "isActiveWindow", lambda: False)
    picker.held = {F8}
    picker._check()
    assert seen == [True, False] and picker.keys() == ["ctrl", "win"]


def test_all_offered_keys_are_known_to_the_listener():
    hotkey = pytest.importorskip("golos.hotkey")
    assert set(widgets._KEYS.values()) | {k for keys in widgets._PRESETS for k in keys} <= set(hotkey.KEY_NAMES)


# ---- settings ----------------------------------------------------------------------------------------


@pytest.fixture
def make_window(app, monkeypatch):
    monkeypatch.setitem(sys.modules, "golos.hotkey", types.SimpleNamespace(
        KEY_NAMES={"ctrl": "Ctrl", "win": "Win", "rctrl": "Правый Ctrl", "f9": "F9", "f8": "F8"}))
    monkeypatch.setitem(sys.modules, "golos.engine", types.SimpleNamespace(ENGINES={"auto": "Авто", "big": "Большая"}))
    monkeypatch.setitem(sys.modules, "golos.audio", types.SimpleNamespace(list_microphones=lambda: ["Mic A", "Mic B"]))
    from golos.ui.settings import SettingsWindow

    windows = []

    def make(cfg=None, history=None):
        w = SettingsWindow(cfg or Config(), history or History(":memory:"))
        w.emitted = []
        w.saved.connect(w.emitted.append)
        windows.append(w)
        return w

    yield make
    for w in windows:
        w.close()


FULL = dict(hotkey=["ctrl", "f8"], double_tap=False, language="ru", engine="big", microphone="Mic B",
            remove_fillers=False, voice_commands=False, sounds=False, keep_history=False, dictionary=["Claude", "Удочка"],
            replacements={"подпись": "С уважением,\nИван", "пусто": ""})


@pytest.mark.parametrize("values", [{}, FULL, {"microphone": "Unplugged", "engine": "gone", "dictionary": ["a", "A", " "]}])
def test_opening_changes_nothing(make_window, values):
    w = make_window(Config(**values))
    assert not w._save_button.isEnabled()
    w.save()
    assert w.emitted == []
    w._sounds.toggle()
    w.save()
    saved = w.emitted[0]
    for name in ("hotkey", "microphone", "engine", "language", "replacements", "double_tap", "keep_history"):
        assert getattr(saved, name) == getattr(Config(**values), name)


def test_save_emits_all_edits(make_window):
    original = Config()
    w = make_window(original)
    w._hotkey.set_keys(FULL["hotkey"])
    for switch in (w._double_tap, w._fillers, w._commands, w._sounds, w._keep_history):
        switch.setChecked(False)
    w._language.setCurrentIndex(1)
    w._engine.setCurrentIndex(1)
    w._microphone.setCurrentIndex(2)
    w._dictionary.setPlainText(" Claude \n\nУдочка\nclaude\n")
    for says, inserts in FULL["replacements"].items():
        w._append_replacement(says, inserts)
    w._append_replacement()  # left empty: ignored
    assert w._save_button.isEnabled()
    w.save()
    assert w.emitted == [Config(**FULL)] and original == Config()
    assert not w._save_button.isEnabled() and w._note.text() == "Сохранено"


def test_fields_without_a_control_survive(make_window):
    from dataclasses import dataclass

    @dataclass
    class Newer(Config):
        secret: int = 1

    w = make_window(Newer(secret=42))
    w._sounds.toggle()
    w.save()
    assert w.emitted[0].secret == 42


def test_closing_discards_edits(make_window):
    w = make_window(Config(dictionary=["Claude"]))
    w._sounds.toggle()
    w._autostart.toggle()
    w._dictionary.setPlainText("x")
    w.close()
    w.show()
    assert w.emitted == [] and w._sounds.isChecked() and w._dictionary.toPlainText() == "Claude"
    assert not autostart.autostart_enabled() and not w._save_button.isEnabled()


def test_autostart_changes_only_on_save(make_window, registry, monkeypatch):
    w = make_window()
    w._autostart.toggle()
    assert not registry.values
    w.save()
    assert autostart.autostart_enabled() and w.emitted == []

    def refuse(on):
        raise PermissionError

    monkeypatch.setattr(autostart, "set_autostart", refuse)
    w._autostart.toggle()
    w._sounds.toggle()
    w.save()
    assert w._autostart.isChecked() and len(w.emitted) == 1 and "автозапуск" in w._note.text()


@pytest.mark.parametrize("rows", [[("", "text")], [("Мой  адрес", "1"), ("мой адрес", "2")]])
def test_bad_replacements_block_saving(make_window, rows):
    w = make_window()
    for row in rows:
        w._append_replacement(*row)
    w.save()
    assert w.emitted == [] and w._pages.currentIndex() == 1 and w._table_error.text()
    w._table.selectRow(0)
    w._remove_replacement()
    assert not w._table_error.text()


def test_cell_being_edited_is_saved(make_window):
    w = make_window()
    w.show()
    w.open_section(1)
    w._add_replacement()
    w._table.item(0, 0).setText("адрес")
    w._table.setCurrentCell(0, 1)
    w._table.editItem(w._table.item(0, 1))
    w._table.findChildren(QLineEdit)[-1].setText("Moscow")
    w.save()
    assert w.emitted[0].replacements == {"адрес": "Moscow"}


def test_microphone_list_failure_keeps_the_default(make_window, monkeypatch):
    def broken():
        raise RuntimeError("no audio")

    monkeypatch.setattr(sys.modules["golos.audio"], "list_microphones", broken)
    w = make_window()
    assert w._microphone.currentText() == "Системный по умолчанию"


def cards(w):
    return [w._entries.itemAt(i).widget() for i in range(w._entries.count())]


def named(card, text):
    return next(b for b in card.findChildren(QPushButton) if b.text() == text)


def test_history(make_window, app, monkeypatch):
    history = History(":memory:")
    for i in range(60):
        history.add(f"запись номер {i}", "chrome.exe")
    w = make_window(history=history)
    w.open_section(2)
    assert len(cards(w)) == 50 and not w._more.isHidden() and w._total.text() == "Всего 180 слов"
    w._show_more()
    assert len(cards(w)) == 60 and w._more.isHidden()
    w._search.setText("НОМЕР 59")
    w._search_changed()
    assert len(cards(w)) == 1
    named(cards(w)[0], "Копировать").click()
    assert app.clipboard().text() == "запись номер 59"
    named(cards(w)[0], "Удалить").click()
    assert history.recent(query="номер 59") == [] and w._total.text() == "Всего 177 слов"
    monkeypatch.setattr(w, "_confirm_clear", lambda: False)
    w._clear.click()
    assert history.words_total() == 177
    monkeypatch.setattr(w, "_confirm_clear", lambda: True)
    w._clear.click()
    assert history.words_total() == 0 and not w._clear.isEnabled()


def test_wording():
    from datetime import date, datetime

    from golos.ui.settings import when, words

    assert [words(n) for n in (0, 1, 3, 11, 21, 112)] == ["0 слов", "1 слово", "3 слова", "11 слов", "21 слово", "112 слов"]
    assert words(12345) == "12\u00a0345 слов"
    today = date(2026, 1, 1)
    assert when(datetime(2026, 1, 1, 9, 5), today) == "Сегодня, 09:05"
    assert when(datetime(2025, 12, 31, 23, 0), today) == "Вчера, 23:00"
    assert when(datetime(2025, 3, 8, 12, 0), today) == "8 марта 2025, 12:00"


# ---- tray --------------------------------------------------------------------------------------------


def test_tray(app):
    tray = Tray()
    paused, opened = [], []
    tray.toggle_pause.connect(paused.append)
    tray.open_settings.connect(lambda: opened.append(1))
    icons = {}
    ready = tray.icon().cacheKey()
    tray.set_state("recording")
    icons["recording"] = tray.icon().cacheKey()
    tray.set_state("processing", "")
    assert tray.icon().cacheKey() == ready
    tray._pause.trigger()
    icons["paused"] = tray.icon().cacheKey()
    assert len({ready, *icons.values()}) == 3 and tray._pause.text() == "Продолжить"
    tray._pause.trigger()
    assert paused == [True, False] and tray.icon().cacheKey() == ready
    tray.set_status("Готов")
    assert tray.toolTip() == "Golos: Готов" and tray._status.text() == "Готов"
    tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
    tray.activated.emit(QSystemTrayIcon.ActivationReason.Context)
    assert opened == [1]
