"""Tray icon with a small menu."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import native, theme


class Tray(QSystemTrayIcon):
    open_settings = Signal()
    toggle_pause = Signal(bool)
    quit_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._icons = {mode: theme.tray_icon(mode) for mode in ("ready", "recording", "paused")}
        self._recording = False

        self._menu = QMenu()
        self._status = self._menu.addAction("Запускаюсь…")
        self._status.setEnabled(False)
        self._menu.addSeparator()
        self._menu.addAction("Настройки").triggered.connect(self.open_settings)
        self._pause = self._menu.addAction("Пауза")
        self._pause.triggered.connect(lambda: self._set_paused(not self._paused))
        self._menu.addSeparator()
        self._menu.addAction("Выход").triggered.connect(self.quit_requested)
        self._paused = False
        self.setContextMenu(self._menu)
        if not native.MAC:  # there a click opens the menu, and the system draws it
            self.activated.connect(self._on_activated)
            self._restyle()
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._restyle)
        self.set_status("Запускаюсь…")
        self._update_icon()

    def set_status(self, text: str) -> None:
        self._status.setText(text)
        self.setToolTip(f"Golos: {text}")

    def set_state(self, state: str, message: str = "") -> None:
        """Takes the same arguments as Overlay.set_state, so one signal can drive both."""
        self._recording = state in ("recording", "locked")
        self._update_icon()

    def _set_paused(self, paused: bool) -> None:
        self._paused = paused
        self._pause.setText("Продолжить" if paused else "Пауза")
        self._update_icon()
        self.toggle_pause.emit(paused)

    def _update_icon(self) -> None:
        self.setIcon(self._icons["paused" if self._paused else "recording" if self._recording else "ready"])

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.open_settings.emit()

    def _restyle(self) -> None:
        self._menu.setStyleSheet(theme.stylesheet(theme.DARK if theme.system_is_dark() else theme.LIGHT))
