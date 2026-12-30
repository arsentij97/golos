"""Colours, stylesheet and code-drawn icons shared by the UI."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPalette, QPen, QPixmap

from . import native


@dataclass(frozen=True)
class Palette:
    window: str
    side: str
    card: str
    field: str
    line: str  # decorative separators
    edge: str  # outlines of controls
    text: str
    muted: str
    accent: str
    accent_hover: str
    on_accent: str
    soft: str  # hover and selected backgrounds
    danger: str


LIGHT = Palette(window="#F5F6F6", side="#ECEEEE", card="#FFFFFF", field="#FFFFFF", line="#E3E6E6", edge="#8A9494",
                text="#1A2020", muted="#5A6464", accent="#0F766E", accent_hover="#0B5F59", on_accent="#FFFFFF",
                soft="#DDEBE9", danger="#B42318")
DARK = Palette(window="#1B1E1F", side="#151819", card="#24282A", field="#1B1E1F", line="#33393B", edge="#758083",
               text="#EDF1F1", muted="#A7B1B2", accent="#5FD0C1", accent_hover="#83DFD3", on_accent="#0B2421",
               soft="#2C3B3A", danger="#FF9387")


def system_is_dark() -> bool:
    return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def qt_palette(p: Palette) -> QPalette:
    q = QPalette()
    R = QPalette.ColorRole
    for role, color in {
        R.Window: p.window, R.WindowText: p.text, R.Base: p.field, R.AlternateBase: p.card, R.Text: p.text,
        R.Button: p.card, R.ButtonText: p.text, R.Highlight: p.accent, R.HighlightedText: p.on_accent,
        R.PlaceholderText: p.muted, R.ToolTipBase: p.card, R.ToolTipText: p.text,
    }.items():
        q.setColor(role, QColor(color))
    return q


def stylesheet(p: Palette) -> str:
    return f"""
* {{ {f'font-family: "{native.FONT}";' if native.FONT else ""} font-size: 14px; color: {p.text}; }}
QWidget#settings, QDialog, QMessageBox {{ background: {p.window}; }}
QWidget#side {{ background: {p.side}; }}
QWidget#footer {{ background: {p.window}; border-top: 1px solid {p.line}; }}
QScrollArea, QWidget#page {{ background: transparent; border: none; }}
QLabel {{ background: transparent; }}
QLabel#brand {{ font-size: 17px; font-weight: 600; }}
QLabel#h1 {{ font-size: 24px; font-weight: 600; }}
QLabel#hint, QLabel#meta {{ color: {p.muted}; font-size: 13px; }}
QLabel#warn {{ color: {p.danger}; font-size: 13px; }}
QFrame#card {{ background: {p.card}; border: 1px solid {p.line}; border-radius: 10px; }}
QFrame#sep {{ background: {p.line}; border: none; max-height: 1px; min-height: 1px; }}

QPushButton {{ background: {p.card}; border: 1px solid {p.edge}; border-radius: 6px; padding: 6px 14px; }}
QPushButton:hover {{ background: {p.soft}; }}
QPushButton:focus {{ border: 2px solid {p.accent}; padding: 5px 13px; }}
QPushButton:disabled, QPushButton#danger:disabled {{ color: {p.muted}; border-color: {p.line}; background: transparent; }}
QPushButton#primary {{ background: {p.accent}; border-color: {p.accent}; color: {p.on_accent}; font-weight: 600; }}
QPushButton#primary:hover {{ background: {p.accent_hover}; border-color: {p.accent_hover}; }}
QPushButton#primary:focus {{ border: 2px solid {p.text}; }}
QPushButton#primary:disabled {{ background: {p.line}; border-color: {p.line}; color: {p.muted}; }}
QPushButton#danger, QPushButton#flatdanger {{ color: {p.danger}; }}
QPushButton#flat, QPushButton#flatdanger {{ background: transparent; border: 1px solid transparent; padding: 4px 8px;
    font-size: 13px; }}
QPushButton#flat {{ color: {p.accent}; }}
QPushButton#flat:hover, QPushButton#flatdanger:hover {{ background: {p.soft}; }}
QPushButton#flat:focus, QPushButton#flatdanger:focus {{ border: 1px solid {p.accent}; }}
QPushButton#nav {{ background: transparent; border: 2px solid transparent; text-align: left; padding: 8px 12px; }}
QPushButton#nav:hover {{ background: {p.line}; }}
QPushButton#nav:checked {{ background: {p.soft}; color: {p.accent}; font-weight: 600; }}
QPushButton#nav:focus {{ border: 2px solid {p.accent}; }}

QLineEdit, QPlainTextEdit, QTableWidget {{ background: {p.field}; border: 1px solid {p.edge}; border-radius: 6px;
    selection-background-color: {p.accent}; selection-color: {p.on_accent}; }}
QLineEdit {{ padding: 6px 10px; }}
QPlainTextEdit {{ padding: 4px 6px; }}
QLineEdit:focus, QPlainTextEdit:focus, QTableWidget:focus {{ border-color: {p.accent}; }}
QTableWidget {{ gridline-color: {p.line}; }}
QTableWidget::item {{ padding: 0 8px; }}
QTableWidget::item:selected {{ background: {p.soft}; color: {p.text}; }}
QTableWidget QLineEdit {{ border: 2px solid {p.accent}; border-radius: 0; padding: 0 6px; }}
QPlainTextEdit#cell {{ border: 2px solid {p.accent}; border-radius: 0; padding: 2px 4px; }}
QHeaderView, QHeaderView::section {{ background: {p.field}; }}
QHeaderView::section {{ color: {p.muted}; font-size: 13px; border: none; border-bottom: 1px solid {p.line};
    padding: 6px 11px; }}
QTableCornerButton::section {{ background: {p.field}; border: none; }}
QComboBox QAbstractItemView {{ background: {p.card}; border: 1px solid {p.edge}; outline: none; padding: 4px;
    selection-background-color: {p.soft}; selection-color: {p.text}; }}
QComboBox QAbstractItemView::item {{ min-height: 30px; padding: 0 8px; }}
QComboBox QAbstractItemView::item:selected {{ background: {p.soft}; color: {p.text}; }}

QProgressBar {{ background: {p.line}; border: none; border-radius: 4px; max-height: 8px; min-height: 8px; }}
QProgressBar::chunk {{ background: {p.accent}; border-radius: 4px; }}
QLabel#key {{ background: {p.field}; border: 1px solid {p.edge}; border-bottom: 3px solid {p.edge}; border-radius: 7px;
    padding: 6px 14px; font-size: 16px; font-weight: 600; }}
QLabel#ok {{ color: {p.accent}; font-weight: 600; }}

QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {p.edge}; border-radius: 3px; min-height: 32px; margin: 2px 3px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QMenu {{ background: {p.card}; border: 1px solid {p.line}; padding: 4px; }}
QMenu::item {{ padding: 7px 28px 7px 14px; border-radius: 4px; }}
QMenu::item:selected {{ background: {p.soft}; }}
QMenu::item:disabled {{ color: {p.muted}; }}
QMenu::separator {{ height: 1px; background: {p.line}; margin: 4px 6px; }}
"""


def _draw_icon(size: int, mode: str) -> QPixmap:
    """A sound source with two waves. Every mode has its own colour and its own shape."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    q = QPainter(pix)
    q.setRenderHint(QPainter.RenderHint.Antialiasing)
    q.scale(size / 32, size / 32)
    q.setPen(Qt.PenStyle.NoPen)
    white = QColor("#FFFFFF")
    if mode == "recording":
        q.setBrush(QColor("#D6402F"))
        q.drawEllipse(QRectF(1, 1, 30, 30))
        q.setBrush(white)
        q.drawEllipse(QPointF(16, 16), 7, 7)
    elif mode == "paused":
        q.setBrush(QColor("#6B7577"))
        q.drawRoundedRect(QRectF(1, 1, 30, 30), 8, 8)
        q.setBrush(white)
        q.drawRoundedRect(QRectF(9.5, 8, 4.5, 16), 1.5, 1.5)
        q.drawRoundedRect(QRectF(18, 8, 4.5, 16), 1.5, 1.5)
    else:
        q.setBrush(QColor("#0F766E"))
        q.drawRoundedRect(QRectF(1, 1, 30, 30), 8, 8)
        q.setBrush(white)
        q.drawEllipse(QPointF(9.5, 16), 3.8, 3.8)
        q.setBrush(Qt.BrushStyle.NoBrush)
        q.setPen(QPen(white, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for r in (8.5, 15):
            q.drawArc(QRectF(9.5 - r, 16 - r, 2 * r, 2 * r), -42 * 16, 84 * 16)
    q.end()
    return pix


def icon(mode: str = "ready") -> QIcon:
    result = QIcon()
    for size in (16, 20, 24, 32, 48, 64, 128):
        result.addPixmap(_draw_icon(size, mode))
    return result


def tray_icon(mode: str) -> QIcon:
    """On macOS a one-colour glyph the menu bar tints itself; recording stays red to stand out."""
    if not native.MAC or mode == "recording":
        return icon(mode)
    result = QIcon()
    for size in (18, 36, 54):
        result.addPixmap(_draw_glyph(size, mode))
    result.setIsMask(True)
    return result


def _draw_glyph(size: int, mode: str) -> QPixmap:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    q = QPainter(pix)
    q.setRenderHint(QPainter.RenderHint.Antialiasing)
    q.scale(size / 18, size / 18)
    q.setPen(Qt.PenStyle.NoPen)
    q.setBrush(Qt.GlobalColor.black)
    if mode == "paused":
        q.drawRoundedRect(QRectF(4.5, 3, 3, 12), 1, 1)
        q.drawRoundedRect(QRectF(10.5, 3, 3, 12), 1, 1)
    else:
        q.drawEllipse(QPointF(4, 9), 2.4, 2.4)
        q.setBrush(Qt.BrushStyle.NoBrush)
        q.setPen(QPen(Qt.GlobalColor.black, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for r in (5.6, 10):
            q.drawArc(QRectF(4 - r, 9 - r, 2 * r, 2 * r), -44 * 16, 88 * 16)
    q.end()
    return pix
