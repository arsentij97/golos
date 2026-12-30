"""Small painted controls used by the settings window."""
from __future__ import annotations

import ctypes

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from . import theme

_user32 = ctypes.WinDLL("user32")
_user32.GetAsyncKeyState.restype = ctypes.c_short


def _colors(widget: QWidget) -> theme.Palette:
    return getattr(widget.window(), "colors", theme.LIGHT)


class Switch(QCheckBox):
    """An on/off switch. A plain checkbox for the keyboard and for screen readers."""

    def __init__(self):
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(48, 28)

    minimumSizeHint = sizeHint

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, event) -> None:
        p, on = _colors(self), self.isChecked()
        q = QPainter(self)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.hasFocus():
            q.setPen(QPen(QColor(p.accent), 2))
            q.drawRoundedRect(QRectF(1, 1, 46, 26), 13, 13)
        track = QRectF(4, 4, 40, 20)
        q.setPen(QPen(QColor(p.accent if on else p.edge), 1.5))
        q.setBrush(QColor(p.accent if on else p.field))
        q.drawRoundedRect(track, 10, 10)
        q.setPen(Qt.PenStyle.NoPen)
        q.setBrush(QColor(p.on_accent if on else p.edge))
        q.drawEllipse(QPointF(track.right() - 10 if on else track.left() + 10, 14), 6, 6)


class Combo(QComboBox):
    def __init__(self):
        super().__init__()
        self.setFixedWidth(270)
        self.setMinimumHeight(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def wheelEvent(self, event) -> None:
        event.ignore()  # scrolling the page must not change settings on the way

    def select(self, value, missing: str) -> None:
        """Selects by data. A value that is not offered stays available under the label `missing`."""
        index = next((i for i in range(self.count()) if self.itemData(i) == value), -1)
        if index < 0:
            self.addItem(missing, value)
            index = self.count() - 1
        self.setCurrentIndex(index)

    def paintEvent(self, event) -> None:
        p = _colors(self)
        q = QPainter(self)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        focus = self.hasFocus()
        q.setPen(QPen(QColor(p.accent if focus else p.edge), 2 if focus else 1))
        q.setBrush(QColor(p.soft if self.underMouse() else p.field))
        inset = 1 if focus else 0.5
        q.drawRoundedRect(QRectF(self.rect()).adjusted(inset, inset, -inset, -inset), 6, 6)
        q.setPen(QColor(p.text))
        text_area = self.rect().adjusted(12, 0, -32, 0)
        text = self.fontMetrics().elidedText(self.currentText(), Qt.TextElideMode.ElideRight, text_area.width())
        q.drawText(text_area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        q.setPen(QPen(QColor(p.muted), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        x, y = self.width() - 18, self.height() / 2
        q.drawPolyline([QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)])


class _CaptureButton(QPushButton):
    """While capturing it swallows key events, so Space, Enter, Tab or Alt do not press or move anything."""

    capturing = False
    useless_key = Signal()  # a key that cannot be part of the hotkey

    def event(self, event) -> bool:
        if self.capturing and event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease,
                                               QEvent.Type.ShortcutOverride):
            if event.type() == QEvent.Type.KeyPress and event.nativeVirtualKey() not in _QT_KEYS:
                self.useless_key.emit()
            event.accept()
            return True
        return super().event(event)


# Windows key code -> config id. Left and right are told apart where the config can.
_KEYS = {0xA2: "ctrl", 0xA3: "rctrl", 0x5B: "win", 0x5C: "win", 0xA4: "alt", 0xA5: "ralt", 0xA0: "shift",
         0xA1: "rshift", 0x14: "capslock", 0x13: "pause", 0x2D: "insert", 0x91: "scrolllock",
         0x05: "mouse4", 0x06: "mouse5"}
_KEYS.update({0x70 + i: f"f{i + 1}" for i in range(24)})
_ESC, _LEFT_CTRL, _RIGHT_ALT = 0x1B, 0xA2, 0xA5
_QT_KEYS = {*_KEYS, _ESC, 0x10, 0x11, 0x12}  # Qt reports Shift, Ctrl and Alt without a side
# Alone, these take part in too many ordinary shortcuts and capital letters.
_NOT_ALONE = ("ctrl", "win", "alt", "shift", "rshift")
_PRESETS = [["ctrl", "win"], ["rctrl"], ["ralt"], ["f9"], ["capslock"], ["mouse4"]]


def _held_keys() -> set[int]:
    return {vk for vk in (*_KEYS, _ESC) if _user32.GetAsyncKeyState(vk) & 0x8000}


class HotkeyPicker(QWidget):
    """Ready-made choices plus "press your own". Polls the keyboard only while waiting for the keys."""

    changed = Signal()
    capturing = Signal(bool)

    def __init__(self):
        super().__init__()
        from ..hotkey import KEY_NAMES

        self._names = KEY_NAMES
        self.combo = Combo()
        self.combo.setAccessibleName("Клавиша для диктовки")
        for keys in _PRESETS:
            if all(k in KEY_NAMES for k in keys):
                self.combo.addItem(self.label(keys), keys)
        self.combo.currentIndexChanged.connect(lambda _: self.changed.emit())
        self.button = _CaptureButton("Нажать своё сочетание…")
        self.button.clicked.connect(self._toggle)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        box.addWidget(self.combo)
        box.addWidget(self.button)
        self._problem = QLabel("", objectName="warn")
        self._problem.setWordWrap(True)
        self._problem.setFixedWidth(self.combo.width())
        self._problem.hide()
        box.addWidget(self._problem)
        self.button.useless_key.connect(
            lambda: self._explain("Эта клавиша не подойдёт. Можно Ctrl, Alt, Shift, Win, F1–F24, Caps Lock."))

        self._poll = QTimer(self, interval=15)
        self._poll.timeout.connect(self._check)
        self._timeout = QTimer(self, singleShot=True, interval=10_000)
        self._timeout.timeout.connect(self.stop_capture)
        self._ignored: set[int] = set()
        self._seen: list[int] = []

    def label(self, keys: list[str]) -> str:
        return " + ".join(self._names.get(k, k) for k in keys)

    def keys(self) -> list[str]:
        return list(self.combo.currentData())

    def set_keys(self, keys: list[str]) -> None:
        self.combo.select(list(keys), self.label(keys))

    def _explain(self, problem: str) -> None:
        self._problem.setText(problem)
        self._problem.setVisible(bool(problem))

    def _toggle(self) -> None:
        if self._poll.isActive():
            self.stop_capture()
            return
        self._explain("")
        self._ignored, self._seen = _held_keys(), []  # e.g. the key that pressed this button
        self.button.capturing = True
        self.button.setText("Нажмите клавиши… (Esc — отмена)")
        self.button.setFocus()
        self._poll.start()
        self._timeout.start()
        self.capturing.emit(True)

    def stop_capture(self) -> None:
        if not self._poll.isActive():
            return
        self._poll.stop()
        self._timeout.stop()
        self.button.capturing = False
        self.button.setText("Нажать своё сочетание…")
        self.capturing.emit(False)

    def _check(self) -> None:
        if not self.window().isActiveWindow():
            self.stop_capture()  # the user went to another app: stop watching the keyboard
            return
        held = _held_keys()
        self._ignored &= held
        held -= self._ignored
        if _ESC in held:
            self.stop_capture()
            return
        new = held - set(self._seen)
        if {_LEFT_CTRL, _RIGHT_ALT} <= new:
            self._ignored.add(_LEFT_CTRL)  # AltGr: Windows adds a left Ctrl nobody pressed
            new.discard(_LEFT_CTRL)
        for vk in sorted(new, key=list(_KEYS).index):
            self._seen.append(vk)
        if self._seen and not set(self._seen) <= held:  # the first key went up: the combination is complete
            keys = list(dict.fromkeys(_KEYS[vk] for vk in self._seen))
            self.stop_capture()
            if len(keys) == 1 and keys[0] in _NOT_ALONE:
                self._explain("Одной этой клавиши мало: она нужна в обычных сочетаниях. Добавьте ещё одну.")
            else:
                self.set_keys(keys)
        elif self._seen:
            self.button.setText(self.label(list(dict.fromkeys(_KEYS[vk] for vk in self._seen))) + "…")
