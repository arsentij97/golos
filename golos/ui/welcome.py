"""The first-run window: what the app does, what it still needs, and a place to try it."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from ..config import Config
from . import native, progress, theme
from .widgets import Card, button, label

_PERMISSIONS = {
    "microphone": ("Микрофон", "Чтобы слышать вас, пока вы держите клавишу."),
    "accessibility": ("Клавиша и вставка", "Чтобы замечать клавишу диктовки и вставлять текст в любой программе."),
}


class WelcomeWindow(QWidget):
    open_settings = Signal()
    retry_requested = Signal()  # the model did not load and the user wants another try

    def __init__(self, cfg: Config):
        super().__init__(objectName="settings")
        from ..hotkey import KEY_NAMES

        if QApplication.style().objectName() != "fusion":
            QApplication.setStyle("Fusion")
        self.colors = theme.LIGHT
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setWindowTitle("Добро пожаловать в Golos")
        self.setWindowIcon(theme.icon())
        keys = [KEY_NAMES.get(k, k) for k in cfg.hotkey]
        self._keys_text = " + ".join(keys)

        page = QWidget(objectName="page")
        box = QVBoxLayout(page)
        box.setContentsMargins(28, 24, 28, 20)
        box.setSpacing(14)
        head = QHBoxLayout()
        head.setSpacing(16)
        mark = QLabel()
        mark.setPixmap(theme.icon().pixmap(52, 52))
        head.addWidget(mark)
        title = QVBoxLayout()
        title.setSpacing(2)
        title.addWidget(label("Говорите, а Golos напечатает", "h1"))
        title.addWidget(label("Русский и английский, в любой программе. Голос не покидает этот компьютер.", "hint"))
        head.addLayout(title, 1)
        box.addLayout(head)

        caps = QWidget()
        row = QHBoxLayout(caps)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        for i, key in enumerate(keys):
            if i:
                row.addWidget(label("+", "hint", wrap=False))
            row.addWidget(label(key, "key", wrap=False))
        caps.setAccessibleName(self._keys_text)
        how = Card()
        how.row("Держите и говорите", "Отпустите, и текст появится там, где стоит курсор.", caps)
        box.addWidget(how)

        self._ready = False
        self._permission_rows: dict[str, tuple[QPushButton, QLabel]] = {}
        self._check = QTimer(self, interval=1000)
        self._check.timeout.connect(self._refresh_permissions)
        if native.MAC:
            box.addWidget(self._build_permissions())

        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        self._bar.setAccessibleName("Загрузка модели")
        self._model_title, self._model_hint = label(""), label("", "hint")
        self._retry = button("Попробовать ещё раз", self._on_retry)
        model = Card()
        model.content(self._model_title, self._model_hint, self._bar, self._retry)
        box.addWidget(model)

        self._try = QPlainTextEdit()
        self._try.setAccessibleName("Попробуйте здесь")
        self._try.setTabChangesFocus(True)
        self._try.setFixedHeight(92)
        self._try.textChanged.connect(self._on_text)
        self._praise = label("Получилось! Так же Golos печатает в любой программе.", "ok")
        self._praise.hide()
        trial = Card()
        trial.content(label("Попробуйте здесь"), self._try, self._praise)
        box.addWidget(trial)
        box.addStretch(1)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        area.setWidget(page)
        area.viewport().setAutoFillBackground(False)
        footer = QWidget(objectName="footer")
        footer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        bottom = QHBoxLayout(footer)
        bottom.setContentsMargins(28, 12, 28, 12)
        bottom.setSpacing(10)
        where = "в строке меню сверху" if native.MAC else "у часов, возле остальных значков"
        bottom.addWidget(label(f"Golos живёт {where}.", "hint"), 1)
        bottom.addWidget(button("Настройки", self.open_settings.emit))
        bottom.addWidget(button("Готово", self.close, "primary"))
        whole = QVBoxLayout(self)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        whole.addWidget(area, 1)
        whole.addWidget(footer)

        QGuiApplication.styleHints().colorSchemeChanged.connect(self._follow_system)
        self._follow_system()
        self._set_model("Готовлю модель распознавания…", "Это нужно один раз.", busy=True)
        self._try.setPlaceholderText("Попробовать можно будет, когда модель загрузится.")
        self.setMinimumWidth(560)
        space = QGuiApplication.primaryScreen().availableGeometry().height() - 60
        self.resize(620, min(space, 790 if native.MAC else 600))

    # ---- model -----------------------------------------------------------------------------------

    def set_progress(self, done: float, total: float) -> None:
        if self._ready and done >= total > 0:
            self.set_ready()  # the second download is over
            return
        if done >= total > 0:
            self._set_model("Модель скачана, запускаю…", "Осталось совсем немного.", busy=True)
            return
        what = "Скачиваю модель для пунктуации и абзацев" if self._ready else "Скачиваю модель распознавания"
        self._set_model(what, f"{progress.describe(done, total)}. Это нужно один раз, "
                        "окно можно закрыть.", busy=total <= 0, value=done / total if total > 0 else 0)

    def set_ready(self) -> None:
        """Speech recognition works. Progress that comes later belongs to the text-tidying model."""
        self._ready = True
        self._set_model("Модель готова", "Дальше Golos работает без интернета.")
        self._try.setPlaceholderText(f"Щёлкните сюда, держите {self._keys_text} и скажите что-нибудь")
        self._try.setFocus()

    def set_error(self, message: str) -> None:
        self._ready = False
        self._set_model("Модель не загрузилась", message, retry=True)

    def _set_model(self, title: str, hint: str, busy: bool = False, value: float | None = None,
                   retry: bool = False) -> None:
        self._model_title.setText(title)
        self._model_hint.setText(hint)
        self._bar.setVisible(busy or value is not None)
        self._bar.setRange(0, 0 if busy else 1000)
        self._bar.setValue(int(1000 * (value or 0)))
        self._retry.setVisible(retry)

    def _on_retry(self) -> None:
        self._set_model("Готовлю модель распознавания…", "Пробую ещё раз.", busy=True)
        self.retry_requested.emit()

    def _on_text(self) -> None:
        self._praise.setVisible(bool(self._try.toPlainText().strip()))

    # ---- permissions (macOS) -----------------------------------------------------------------------

    def _build_permissions(self) -> QWidget:
        from ..permissions import open_permission, permission_help, permissions, restart_needed

        self._read_permissions, self._permission_help, self._restart_needed = permissions, permission_help, restart_needed
        card = Card()
        for name in permissions():
            title, hint = _PERMISSIONS.get(name, (name, ""))
            allow = button("Разрешить", lambda name=name: open_permission(name))
            allow.setAccessibleName(f"Разрешить: {title}")
            given = label("✓ Есть", "ok", wrap=False)
            control = QWidget()
            row = QHBoxLayout(control)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(allow)
            row.addWidget(given)
            card.row(title, hint, control)
            self._permission_rows[name] = (allow, given)
        self._how_to_allow = label("", "hint")
        self._restart = button("Перезапустить Golos", self._on_restart)
        card.content(self._how_to_allow, self._restart)
        self._refresh_permissions()
        return card

    def _on_restart(self) -> None:
        from ..permissions import restart

        if restart():
            QApplication.quit()

    def _refresh_permissions(self) -> None:
        state = self._read_permissions()
        missing = [name for name, granted in state.items() if not granted]
        self._how_to_allow.setText("\n".join(self._permission_help(name) for name in missing))
        self._how_to_allow.setVisible(bool(missing))
        self._restart.setVisible(self._restart_needed())
        for name, granted in state.items():
            if name in self._permission_rows:
                allow, given = self._permission_rows[name]
                allow.setVisible(not granted)
                given.setVisible(granted)

    # ---- window ----------------------------------------------------------------------------------

    def showEvent(self, event) -> None:
        if self._permission_rows:
            self._check.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._check.stop()
        super().hideEvent(event)

    def present(self) -> None:
        native.present(self)

    def _follow_system(self) -> None:
        self.apply_theme(theme.system_is_dark())

    def apply_theme(self, dark: bool) -> None:
        self.colors = theme.DARK if dark else theme.LIGHT
        self.setPalette(theme.qt_palette(self.colors))
        self.setStyleSheet(theme.stylesheet(self.colors))
