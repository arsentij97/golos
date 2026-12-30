"""Small painted controls used by the settings window."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
                               QSizePolicy, QStyledItemDelegate, QVBoxLayout, QWidget)

from . import native, theme

_K = Qt.Key
_USEFUL = {_K.Key_Control, _K.Key_Meta, _K.Key_Alt, _K.Key_AltGr, _K.Key_Shift, _K.Key_Escape, _K.Key_CapsLock,
           _K.Key_Pause, _K.Key_Insert, _K.Key_ScrollLock, *(_K(_K.Key_F1.value + i) for i in range(24))}


def _colors(widget: QWidget) -> theme.Palette:
    return getattr(widget.window(), "colors", theme.LIGHT)


def label(text: str, kind: str = "", wrap: bool = True) -> QLabel:
    result = QLabel(text)
    result.setObjectName(kind)
    result.setWordWrap(wrap)
    result.setTextFormat(Qt.TextFormat.PlainText)
    return result


def button(text: str, on_click, kind: str = "") -> QPushButton:
    result = QPushButton(text)
    result.setObjectName(kind)
    result.setCursor(Qt.CursorShape.PointingHandCursor)
    result.clicked.connect(lambda: on_click())
    return result


class Card(QFrame):
    """A rounded box of rows divided by thin lines."""

    def __init__(self):
        super().__init__(objectName="card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(18, 6, 18, 6)
        self.box.setSpacing(0)

    def _separate(self) -> None:
        if self.box.count():
            self.box.addWidget(QFrame(objectName="sep"))

    def row(self, title: str, hint: str, control: QWidget) -> None:
        self._separate()
        line = QHBoxLayout()
        line.setContentsMargins(0, 12, 0, 12)
        line.setSpacing(20)
        text = QVBoxLayout()
        text.setSpacing(3)
        text.addStretch()
        name = label(title)
        name.setBuddy(control)
        text.addWidget(name)
        if hint:
            text.addWidget(label(hint, "hint"))
        text.addStretch()
        if not control.accessibleName():
            control.setAccessibleName(title)
        line.addLayout(text, 1)
        line.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self.box.addLayout(line)

    def block(self, title: str, hint: str, *content) -> None:
        self.content(label(title), label(hint, "hint"), 6, *content)

    def content(self, *items) -> None:
        """Widgets and layouts one under another; a number adds that much space."""
        self._separate()
        inner = QVBoxLayout()
        inner.setContentsMargins(0, 12, 0, 14)
        inner.setSpacing(5)
        for item in items:
            if isinstance(item, int):
                inner.addSpacing(item)
            elif isinstance(item, QWidget):
                inner.addWidget(item)
            else:
                inner.addLayout(item)
        self.box.addLayout(inner)


class MultilineDelegate(QStyledItemDelegate):
    """Table cells that hold several lines: rows grow with the text, and Enter starts a new line."""

    def sizeHint(self, option, index) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(size.width(), min(118, max(34, size.height())))

    def createEditor(self, parent, option, index) -> QWidget:
        return QPlainTextEdit(parent, objectName="cell")

    def setEditorData(self, editor, index) -> None:
        editor.setPlainText(index.data(Qt.ItemDataRole.EditRole) or "")
        editor.moveCursor(QTextCursor.MoveOperation.End)

    def setModelData(self, editor, model, index) -> None:
        model.setData(index, editor.toPlainText())

    def updateEditorGeometry(self, editor, option, index) -> None:
        rect = QRect(option.rect)
        rect.setHeight(max(rect.height(), 96))
        rect.moveBottom(min(rect.bottom(), max(editor.parentWidget().height() - 1, rect.height())))
        editor.setGeometry(rect)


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
            if event.type() == QEvent.Type.KeyPress and event.key() not in _USEFUL:
                self.useless_key.emit()
            event.accept()
            return True
        return super().event(event)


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
        def known(key: str) -> str:
            return key if key in KEY_NAMES else native.ALIASES.get(key, key)

        self._ids = {code: known(key) for code, key in native.KEYS.items() if known(key) in KEY_NAMES}
        self._not_alone = {known(key) for key in native.NOT_ALONE}
        for keys in ([known(k) for k in preset] for preset in native.PRESETS):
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
        self.button.useless_key.connect(self._useless)
        self._watcher = native.KeyWatcher(self._useless)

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

    def _useless(self) -> None:
        self._explain(f"Эта клавиша не подойдёт. {native.KEYS_HELP}")

    def _explain(self, problem: str) -> None:
        self._problem.setText(problem)
        self._problem.setVisible(bool(problem))

    def _toggle(self) -> None:
        if self._poll.isActive():
            self.stop_capture()
            return
        self._explain("")
        self._watcher.start()
        self._ignored, self._seen = self._watcher.held(), []  # e.g. the key that pressed this button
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
        self._watcher.stop()
        self._timeout.stop()
        self.button.capturing = False
        self.button.setText("Нажать своё сочетание…")
        self.capturing.emit(False)

    def _check(self) -> None:
        if not self.window().isActiveWindow():
            self.stop_capture()  # the user went to another app: stop watching the keyboard
            return
        held = {code for code in self._watcher.held() if code in self._ids or code == native.ESC}
        self._ignored &= held
        held -= self._ignored
        if native.ESC in held:
            self.stop_capture()
            return
        new = held - set(self._seen)
        if native.ALTGR and new.issuperset(native.ALTGR):
            self._ignored.add(native.ALTGR[0])
            new.discard(native.ALTGR[0])
        for vk in sorted(new, key=list(native.KEYS).index):
            self._seen.append(vk)
        if self._seen and not set(self._seen) <= held:  # the first key went up: the combination is complete
            keys = list(dict.fromkeys(self._ids[vk] for vk in self._seen))
            self.stop_capture()
            if len(keys) == 1 and keys[0] in self._not_alone:
                self._explain("Одной этой клавиши мало: она нужна в обычных сочетаниях. Добавьте ещё одну.")
            else:
                self.set_keys(keys)
        elif self._seen:
            self.button.setText(self.label(list(dict.fromkeys(self._ids[vk] for vk in self._seen))) + "…")
