"""Settings window. Edits a copy: nothing changes until the user presses Save."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
                               QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..config import Config
from . import autostart, theme
from .widgets import Combo, HotkeyPicker, Switch

SECTIONS = ("Основное", "Текст", "История")
_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября",
           "декабря")
_COMMANDS = (("«новая строка»", "перейти на следующую строку"), ("«новый абзац»", "оставить пустую строку"),
             ("«нажми энтер»", "в конце фразы: отправить сообщение"))
_HISTORY_PAGE = 50
_PREVIEW = 400  # characters of a long dictation shown in the list


def words(n: int) -> str:
    form = "слов" if n % 100 in range(11, 15) else {1: "слово", 2: "слова", 3: "слова", 4: "слова"}.get(n % 10, "слов")
    return f"{n:,} {form}".replace(",", "\u00a0")


def when(moment: datetime, today: date) -> str:
    day = moment.date()
    if day == today:
        name = "Сегодня"
    elif day == today - timedelta(days=1):
        name = "Вчера"
    else:
        name = f"{day.day} {_MONTHS[day.month - 1]}" + (f" {day.year}" if day.year != today.year else "")
    return f"{name}, {moment:%H:%M}"


def _label(text: str, kind: str = "", wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setObjectName(kind)
    label.setWordWrap(wrap)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _button(text: str, on_click, kind: str = "") -> QPushButton:
    button = QPushButton(text)
    button.setObjectName(kind)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(lambda: on_click())
    return button


class _Card(QFrame):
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
        name = _label(title)
        name.setBuddy(control)
        text.addWidget(name)
        if hint:
            text.addWidget(_label(hint, "hint"))
        text.addStretch()
        if not control.accessibleName():
            control.setAccessibleName(title)
        line.addLayout(text, 1)
        line.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self.box.addLayout(line)

    def block(self, title: str, hint: str, *content) -> None:
        self._separate()
        inner = QVBoxLayout()
        inner.setContentsMargins(0, 12, 0, 14)
        inner.setSpacing(3)
        inner.addWidget(_label(title))
        inner.addWidget(_label(hint, "hint"))
        inner.addSpacing(8)
        for item in content:
            inner.addWidget(item) if isinstance(item, QWidget) else inner.addLayout(item)
        self.box.addLayout(inner)


class SettingsWindow(QWidget):
    saved = Signal(object)
    # True while the user is pressing a new hotkey: the app should not react to the old one meanwhile.
    capturing_hotkey = Signal(bool)

    def __init__(self, cfg: Config, history):
        super().__init__(objectName="settings")
        if QApplication.style().objectName() != "fusion":
            QApplication.setStyle("Fusion")  # the only built-in style that takes a stylesheet cleanly
        self._cfg, self._history = cfg, history
        self._loading = self._outdated = False
        self._shown_entries = _HISTORY_PAGE
        self.colors = theme.LIGHT
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setWindowTitle("Golos — настройки")
        self.setWindowIcon(theme.icon())
        self.setMinimumSize(720, 480)
        self.resize(880, min(740, QGuiApplication.primaryScreen().availableGeometry().height() - 60))

        self._pages = QStackedWidget()
        self._nav = QButtonGroup(self)
        side = QWidget(objectName="side")
        side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        side.setFixedWidth(196)
        menu = QVBoxLayout(side)
        menu.setContentsMargins(12, 18, 12, 18)
        menu.setSpacing(4)
        brand = QHBoxLayout()
        brand.setContentsMargins(10, 0, 0, 14)
        brand.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(theme.icon().pixmap(26, 26))
        brand.addWidget(mark)
        brand.addWidget(_label("Golos", "brand"), 1)
        menu.addLayout(brand)
        for i, (name, build) in enumerate(zip(SECTIONS, (self._build_general, self._build_text, self._build_history))):
            button = _button(name, lambda i=i: self.open_section(i), "nav")
            button.setCheckable(True)
            self._nav.addButton(button, i)
            menu.addWidget(button)
            self._pages.addWidget(build())
        menu.addStretch()

        footer = QWidget(objectName="footer")
        footer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        bottom = QHBoxLayout(footer)
        bottom.setContentsMargins(28, 12, 28, 12)
        bottom.setSpacing(10)
        self._note = _label("", "hint")
        self._save_button = _button("Сохранить", self.save, "primary")
        bottom.addWidget(self._note, 1)
        bottom.addWidget(_button("Закрыть", self.close))
        bottom.addWidget(self._save_button)

        right = QVBoxLayout()
        right.setSpacing(0)
        right.addWidget(self._pages, 1)
        right.addWidget(footer)
        whole = QHBoxLayout(self)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        whole.addWidget(side)
        whole.addLayout(right, 1)

        QShortcut(QKeySequence.StandardKey.Save, self, self.save)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.close)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._follow_system)
        self._follow_system()
        self.open_section(0)
        self._load()

    # ---- pages -----------------------------------------------------------------------------------

    def _page(self, title: str) -> tuple[QScrollArea, QVBoxLayout]:
        page = QWidget(objectName="page")
        box = QVBoxLayout(page)
        box.setContentsMargins(28, 22, 28, 22)
        box.setSpacing(14)
        box.addWidget(_label(title, "h1"))
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        area.setWidget(page)
        area.viewport().setAutoFillBackground(False)
        return area, box

    def _switch(self) -> Switch:
        switch = Switch()
        switch.toggled.connect(self._edited)
        return switch

    def _combo(self) -> Combo:
        combo = Combo()
        combo.currentIndexChanged.connect(self._edited)
        return combo

    def _build_general(self) -> QWidget:
        area, box = self._page("Основное")
        self._hotkey = HotkeyPicker()
        self._hotkey.changed.connect(self._edited)
        self._hotkey.capturing.connect(self.capturing_hotkey)
        self._double_tap = self._switch()
        keys = _Card()
        keys.row("Клавиша для диктовки", "Держите и говорите. Отпустите, и текст появится там, где стоит курсор.",
                 self._hotkey)
        keys.row("Диктовка без удержания", "Нажмите клавишу дважды, чтобы начать, и ещё раз, чтобы закончить.",
                 self._double_tap)
        box.addWidget(keys)

        self._microphone, self._language, self._engine = self._combo(), self._combo(), self._combo()
        speech = _Card()
        speech.row("Микрофон", "", self._microphone)
        speech.row("Язык", "«Авто» подходит, если вы смешиваете русский и английский.", self._language)
        speech.row("Распознавание", "Всё работает на этом компьютере, запись никуда не отправляется.", self._engine)
        box.addWidget(speech)

        self._sounds, self._autostart = self._switch(), self._switch()
        system = _Card()
        system.row("Звуки", "Тихий сигнал в начале и в конце записи.", self._sounds)
        system.row("Запускать вместе с Windows", "", self._autostart)
        box.addWidget(system)
        box.addStretch(1)
        return area

    def _build_text(self) -> QWidget:
        area, box = self._page("Текст")
        self._fillers, self._commands = self._switch(), self._switch()
        rules = _Card()
        rules.row("Убирать слова-паразиты", "Звуки вроде «э-э», «эм», «ммм» не попадут в текст.", self._fillers)
        rules.row("Голосовые команды", "\n".join(f"{say} — {does}" for say, does in _COMMANDS), self._commands)
        box.addWidget(rules)

        self._dictionary = QPlainTextEdit()
        self._dictionary.setAccessibleName("Словарь")
        self._dictionary.setPlaceholderText("Имя, название, термин")
        self._dictionary.setTabChangesFocus(True)
        self._dictionary.setFixedHeight(120)
        self._dictionary.textChanged.connect(self._edited)
        vocabulary = _Card()
        vocabulary.block("Словарь", "Имена, названия и термины, которые часто слышатся неправильно. Одно слово на строку.",
                         self._dictionary)
        box.addWidget(vocabulary)

        self._table = table = QTableWidget(0, 2)
        table.setAccessibleName("Замены")
        table.setHorizontalHeaderLabels(["Вы говорите", "Вставится"])
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setHighlightSections(False)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(34)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.AllEditTriggers)
        table.setTabKeyNavigation(True)
        table.setFixedHeight(180)
        table.itemChanged.connect(self._edited)
        table.itemSelectionChanged.connect(self._update_remove)
        self._remove = _button("Удалить", self._remove_replacement)
        self._table_error = _label("", "warn")
        self._table_error.hide()
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 8, 0, 0)
        actions.setSpacing(8)
        actions.addWidget(_button("Добавить", self._add_replacement))
        actions.addWidget(self._remove)
        actions.addWidget(self._table_error, 1)
        actions.addStretch()
        swaps = _Card()
        swaps.block("Замены", "Скажите короткую фразу, а вставится то, что нужно: адрес, ссылка, подпись.", table, actions)
        box.addWidget(swaps)
        box.addStretch(1)
        return area

    def _build_history(self) -> QWidget:
        area, box = self._page("История")
        self._keep_history = self._switch()
        card = _Card()
        card.row("Сохранять историю",
                 "Хранится только на этом компьютере. Если выключить, старые записи останутся, пока вы их не удалите.",
                 self._keep_history)
        box.addWidget(card)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Найти в истории")
        self._search.setAccessibleName("Найти в истории")
        self._search.setClearButtonEnabled(True)
        self._search_delay = QTimer(self, singleShot=True, interval=200)
        self._search_delay.timeout.connect(self._search_changed)
        self._search.textChanged.connect(lambda: self._search_delay.start())
        self._total = _label("", "hint", wrap=False)
        self._clear = _button("Очистить всё", self._clear_history, "danger")
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(self._search, 1)
        top.addWidget(self._total)
        top.addWidget(self._clear)
        box.addLayout(top)

        self._entries = QVBoxLayout()
        self._entries.setSpacing(8)
        box.addLayout(self._entries)
        self._more = _button("Показать ещё", self._show_more)
        box.addWidget(self._more, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addStretch(1)
        return area

    def open_section(self, index: int) -> None:
        self._hotkey.stop_capture()
        self._nav.button(index).setChecked(True)
        self._pages.setCurrentIndex(index)
        if index == 2:
            self.refresh_history()

    # ---- config <-> controls ---------------------------------------------------------------------

    def _load(self) -> None:
        """Fills the controls from the saved config, dropping any edits."""
        from ..audio import list_microphones
        from ..engine import ENGINES

        try:
            microphones = list_microphones()
        except Exception:
            microphones = []  # no audio service or no device: the default stays selectable
        cfg = self._cfg
        self._loading = True
        self._hotkey.set_keys(cfg.hotkey)
        self._double_tap.setChecked(cfg.double_tap)
        self._fill(self._microphone, [("Системный по умолчанию", ""), *((m, m) for m in microphones)],
                   cfg.microphone, f"Не подключён: {cfg.microphone}")
        self._fill(self._language, [("Авто", "auto"), ("Русский", "ru"), ("English", "en")], cfg.language, cfg.language)
        self._fill(self._engine, [(name, key) for key, name in ENGINES.items()], cfg.engine, cfg.engine)
        self._sounds.setChecked(cfg.sounds)
        try:
            self._autostart_was = autostart.autostart_enabled()
        except OSError:
            self._autostart_was = False
        self._autostart.setChecked(self._autostart_was)
        self._fillers.setChecked(cfg.remove_fillers)
        self._commands.setChecked(cfg.voice_commands)
        self._dictionary.setPlainText("\n".join(cfg.dictionary))
        self._table.setRowCount(0)
        for says, inserts in cfg.replacements.items():
            self._append_replacement(says, inserts)
        self._table.setCurrentCell(-1, -1)
        self._keep_history.setChecked(cfg.keep_history)
        self._loading = False
        self._baseline = self._collect()
        self._set_error("")
        self._update_remove()
        self._edited()

    @staticmethod
    def _fill(combo: Combo, items, value, missing: str) -> None:
        combo.clear()
        for name, data in items:
            combo.addItem(name, data)
        combo.select(value, missing)
        for i in range(combo.count()):
            combo.setItemData(i, combo.itemText(i), Qt.ItemDataRole.ToolTipRole)

    def _rows(self) -> list[tuple[str, str]]:
        def text(row, column):
            item = self._table.item(row, column)
            return item.text() if item else ""

        rows = [(text(r, 0).strip(), text(r, 1)) for r in range(self._table.rowCount())]
        return [(says, inserts) for says, inserts in rows if says or inserts.strip()]

    def _collect(self) -> Config:
        """The config as shown on screen. Fields without a control keep their values."""
        dictionary = {}
        for line in self._dictionary.toPlainText().splitlines():
            if line.strip():
                dictionary.setdefault(line.strip().lower(), line.strip())
        return replace(
            self._cfg,
            hotkey=self._hotkey.keys(), double_tap=self._double_tap.isChecked(),
            microphone=self._microphone.currentData(), language=self._language.currentData(),
            engine=self._engine.currentData(), sounds=self._sounds.isChecked(),
            remove_fillers=self._fillers.isChecked(), voice_commands=self._commands.isChecked(),
            dictionary=list(dictionary.values()), replacements=dict(self._rows()),
            keep_history=self._keep_history.isChecked(),
        )

    def _changed(self) -> bool:
        return self._collect() != self._baseline or self._autostart.isChecked() != self._autostart_was

    def _edited(self, *_) -> None:
        if self._loading:
            return
        changed = self._changed() or self._problem() != ""
        self._save_button.setEnabled(changed)
        self._note.setText("Есть несохранённые изменения" if changed else "")
        self._set_error("")

    def _problem(self) -> str:
        seen = set()
        for says, _ in self._rows():
            key = " ".join(says.lower().split())
            if not key:
                return "Заполните столбец «Вы говорите»"
            if key in seen:
                return f"Фраза «{says}» указана дважды"
            seen.add(key)
        return ""

    def _set_error(self, text: str) -> None:
        self._table_error.setText(text)
        self._table_error.setVisible(bool(text))

    def save(self) -> None:
        self._hotkey.stop_capture()
        self._table.setCurrentCell(-1, -1)  # commits a cell that is still being edited
        problem = self._problem()
        if problem:
            self.open_section(1)
            self._set_error(problem)
            self._pages.currentWidget().ensureWidgetVisible(self._table_error)
            return
        if not self._changed():
            return
        note = "Сохранено"
        if self._autostart.isChecked() != self._autostart_was:
            try:
                autostart.set_autostart(self._autostart.isChecked())
                self._autostart_was = self._autostart.isChecked()
            except OSError:
                note = "Сохранено, но Windows не дала изменить автозапуск"
                self._autostart.setChecked(self._autostart_was)
        new = self._collect()
        if new != self._baseline:
            self._cfg = self._baseline = new
            self.saved.emit(replace(new))
        self._edited()
        self._note.setText(note)

    # ---- replacements ----------------------------------------------------------------------------

    def _append_replacement(self, says: str = "", inserts: str = "") -> int:
        row = self._table.rowCount()
        self._table.insertRow(row)
        for column, text in enumerate((says, inserts)):
            self._table.setItem(row, column, QTableWidgetItem(text))
        return row

    def _add_replacement(self) -> None:
        row = self._append_replacement()
        self._table.setCurrentCell(row, 0)
        self._table.setFocus()
        self._table.editItem(self._table.item(row, 0))

    def _remove_replacement(self) -> None:
        for row in sorted({i.row() for i in self._table.selectedIndexes()}, reverse=True):
            self._table.removeRow(row)
        self._edited()

    def _update_remove(self) -> None:
        self._remove.setEnabled(bool(self._table.selectedIndexes()))

    # ---- history ---------------------------------------------------------------------------------

    def refresh_history(self) -> None:
        """Rebuilds the list. The app may call this after adding an entry."""
        if self._pages.currentIndex() != 2:
            return
        while item := self._entries.takeAt(0):
            item.widget().hide()
            item.widget().deleteLater()
        query = self._search.text()
        entries = self._history.recent(self._shown_entries + 1, query)
        for entry in entries[:self._shown_entries]:
            self._entries.addWidget(self._entry_card(entry))
        if not entries:
            empty = _label("Ничего не нашлось" if query.strip() else "Здесь появится всё, что вы надиктуете", "hint")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setContentsMargins(0, 36, 0, 36)
            self._entries.addWidget(empty)
        self._more.setVisible(len(entries) > self._shown_entries)
        total = self._history.words_total()
        self._total.setText(f"Всего {words(total)}")
        self._clear.setEnabled(bool(entries) or total > 0)

    def _entry_card(self, entry) -> QWidget:
        card = QFrame(objectName="card")
        box = QVBoxLayout(card)
        box.setContentsMargins(18, 8, 10, 12)
        box.setSpacing(4)
        app = entry.app.removesuffix(".exe")
        moment = when(entry.created, date.today())
        meta = _label(f"{moment} · {app}" if app else moment, "meta", wrap=False)
        meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        copy = _button("Копировать", lambda: self._copy_entry(entry, copy), "flat")
        copy.setAccessibleName(f"Копировать: {moment}")
        delete = _button("Удалить", lambda: self._delete_entry(entry), "flatdanger")
        delete.setAccessibleName(f"Удалить: {moment}")
        top = QHBoxLayout()
        top.setSpacing(2)
        top.addWidget(meta, 1)
        top.addWidget(copy)
        top.addWidget(delete)
        box.addLayout(top)
        shown = entry.text if len(entry.text) <= _PREVIEW else entry.text[:_PREVIEW].rstrip() + "…"
        text = _label(shown)
        text.setContentsMargins(0, 0, 8, 0)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(text)
        return card

    def _search_changed(self) -> None:
        self._shown_entries = _HISTORY_PAGE
        self.refresh_history()

    def _show_more(self) -> None:
        self._shown_entries += _HISTORY_PAGE
        self.refresh_history()

    def _copy_entry(self, entry, button: QPushButton) -> None:
        QGuiApplication.clipboard().setText(entry.text)
        button.setText("Скопировано")
        QTimer.singleShot(1500, button, lambda: button.setText("Копировать"))

    def _delete_entry(self, entry) -> None:
        self._history.delete(entry.id)
        self.refresh_history()

    def _clear_history(self) -> None:
        if self._confirm_clear():
            self._history.clear()
            self._search.clear()
            self._search_delay.stop()
            self._search_changed()

    def _confirm_clear(self) -> bool:
        box = QMessageBox(QMessageBox.Icon.Warning, "Очистить историю", "Удалить всю историю диктовок?", parent=self)
        box.setInformativeText("Вернуть её будет нельзя.")
        yes = box.addButton("Удалить всё", QMessageBox.ButtonRole.DestructiveRole)
        no = box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        return box.clickedButton() is yes

    # ---- window ----------------------------------------------------------------------------------

    def _follow_system(self) -> None:
        self.apply_theme(theme.system_is_dark())

    def apply_theme(self, dark: bool) -> None:
        self.colors = theme.DARK if dark else theme.LIGHT
        self.setPalette(theme.qt_palette(self.colors))
        self.setStyleSheet(theme.stylesheet(self.colors))

    def closeEvent(self, event) -> None:
        self._hotkey.stop_capture()
        self._outdated = True
        super().closeEvent(event)

    def showEvent(self, event) -> None:
        if self._outdated and not event.spontaneous():  # reopened: drop old edits, look for new microphones
            self._load()
            self._note.setText("")
            self.refresh_history()
        self._outdated = False
        super().showEvent(event)
