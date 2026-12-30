"""The small pill above the taskbar that shows what dictation is doing.

It must never take focus from the user's app, so it is a no-activate tool window, and mouse clicks fall
through it except in the hands-free state, where it has buttons.
"""
from __future__ import annotations

import ctypes
import math
import time
from collections import deque
from ctypes import wintypes

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen, QScreen
from PySide6.QtWidgets import QWidget

STATES = ("hidden", "loading", "recording", "locked", "processing", "done", "error")
DONE_SECONDS, ERROR_SECONDS = 0.7, 4.0
FADE_IN, FADE_OUT = 0.10, 0.22

WIDTH, HEIGHT = 460, 60
PILL_HEIGHT = 40
BOTTOM_GAP = 12  # between the pill and the taskbar
MAX_TEXT = 370

BARS, BAR_WIDTH, BAR_STEP, BAR_MAX = 17, 3.0, 6.0, 24.0
BARS_WIDTH = (BARS - 1) * BAR_STEP + BAR_WIDTH
RIPPLE = 0.030  # seconds a sound takes to travel one bar outwards
BUTTON = 28.0

BACKGROUND, HAIRLINE = QColor(20, 24, 25, 246), QColor(255, 255, 255, 46)
TEXT, CORAL, AMBER, TEAL = QColor("#EDF1F1"), QColor("#FF6F5E"), QColor("#FFB964"), QColor("#5FD0C1")

_GWL_EXSTYLE = -20
_WS_EX_TOPMOST, _WS_EX_TRANSPARENT, _WS_EX_TOOLWINDOW = 0x8, 0x20, 0x80
_WS_EX_APPWINDOW, _WS_EX_LAYERED, _WS_EX_NOACTIVATE = 0x40000, 0x80000, 0x08000000
_HWND_TOPMOST = -1
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE = 0x1, 0x2, 0x10


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


_user32 = ctypes.WinDLL("user32")  # a private handle: argtypes set here do not leak into other modules
_user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
_user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, wintypes.UINT]
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.MonitorFromWindow.restype = wintypes.HMONITOR
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]


def _active_monitor_origin() -> tuple[int, int] | None:
    """Top-left corner, in physical pixels, of the monitor with the active window."""
    window = _user32.GetForegroundWindow()
    if not window:
        return None
    info = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
    if not _user32.GetMonitorInfoW(_user32.MonitorFromWindow(window, 2), ctypes.byref(info)):
        return None
    return info.rcMonitor.left, info.rcMonitor.top


def _find_screen(origin: tuple[int, int] | None, screens: list[QScreen], primary: QScreen) -> QScreen:
    # Qt scales a screen's size but keeps its physical top-left corner, so corners match at any DPI.
    for screen in screens:
        if (screen.geometry().x(), screen.geometry().y()) == origin:
            return screen
    return primary


def _place_on(area: QRect) -> QRect:
    pill_offset = (HEIGHT - PILL_HEIGHT) // 2
    x = area.x() + (area.width() - WIDTH) // 2
    return QRect(x, area.y() + area.height() - BOTTOM_GAP - HEIGHT + pill_offset, WIDTH, HEIGHT)


def _wrap(text: str, metrics: QFontMetricsF, width: float) -> list[str]:
    """At most two lines; whatever does not fit is cut with an ellipsis."""
    first, rest = "", text.split()
    while rest and metrics.horizontalAdvance(f"{first} {rest[0]}".strip()) <= width:
        first = f"{first} {rest.pop(0)}".strip()
    lines = [first] if first else []
    if rest:
        lines.append(metrics.elidedText(" ".join(rest), Qt.TextElideMode.ElideRight, width))
    return lines


class Overlay(QWidget):
    cancel_clicked = Signal()
    stop_clicked = Signal()

    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setWindowTitle("Golos")
        self.setFixedSize(WIDTH, HEIGHT)
        font = QFont("Segoe UI")
        font.setPixelSize(14)
        self.setFont(font)

        self._state = "hidden"
        self._lines: list[str] = []
        self._clock = time.perf_counter
        self._last_frame = self._since = 0.0
        self._pill_width = 0.0
        self._opacity = 0.0
        self._leaving = False
        self._level = self._smooth = 0.0
        self._level_at = 0.0
        self._trail: deque[tuple[float, float]] = deque(maxlen=64)
        self._hover = self._pressed = ""

        self._frames = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self._frames.timeout.connect(self._advance)
        self._hold = QTimer(self, singleShot=True)
        self._hold.timeout.connect(self._leave)

    # ---- API -------------------------------------------------------------------------------------

    def set_state(self, state: str, message: str = "") -> None:
        if state not in STATES:
            raise ValueError(f"unknown overlay state: {state!r}")
        before, self._state = self._state, state
        self._hold.stop()
        self._leaving = False
        if state == "hidden":
            self._frames.stop()
            self.hide()
            self._pill_width = self._opacity = 0.0
            return

        now = self._clock()
        if state != before:
            self._since = now
        if state in ("recording", "locked") and before not in ("recording", "locked"):
            self._trail.clear()
            self._level = self._smooth = 0.0
        if state != "locked":
            self._hover = self._pressed = ""
            self.unsetCursor()
        text = message or {"loading": "Загружаю модель…", "error": "Не получилось. Попробуйте ещё раз"}.get(state, "")
        self._lines = _wrap(text, QFontMetricsF(self.font()), MAX_TEXT)

        if before == "hidden" or state == "recording":
            self._place()
        if before == "hidden":
            self._pill_width = self._target_width() * 0.8
        if not self.isVisible():
            self.show()
        self._apply_window_styles()
        if state in ("done", "error"):
            self._hold.start(int((DONE_SECONDS if state == "done" else ERROR_SECONDS) * 1000))
        self._last_frame = now
        self._frames.start()
        self.update()

    def set_level(self, level: float) -> None:
        self._level = min(1.0, max(0.0, level))
        self._level_at = self._clock()

    # ---- window ----------------------------------------------------------------------------------

    def _place(self) -> None:
        screen = _find_screen(_active_monitor_origin(), QGuiApplication.screens(), QGuiApplication.primaryScreen())
        self.setScreen(screen)
        self.setGeometry(_place_on(screen.availableGeometry()))

    def _apply_window_styles(self) -> None:
        if QGuiApplication.platformName() != "windows":
            return
        hwnd = int(self.winId())
        old = _user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
        new = (old | _WS_EX_LAYERED | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE) & ~(_WS_EX_APPWINDOW | _WS_EX_TRANSPARENT)
        if self._state != "locked":
            new |= _WS_EX_TRANSPARENT
        if new != old:
            _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, new)
        # Other always-on-top windows may have covered the pill since last time.
        _user32.SetWindowPos(hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE)

    # ---- animation -------------------------------------------------------------------------------

    def _leave(self) -> None:
        self._leaving = True
        self._last_frame = self._clock()
        self._frames.start()

    def _advance(self) -> None:
        now = self._clock()
        dt = min(0.1, now - self._last_frame)
        self._last_frame = now

        if self._leaving:
            self._opacity = max(0.0, self._opacity - dt / FADE_OUT)
            if self._opacity == 0.0:
                self.set_state("hidden")
                return
        else:
            self._opacity = min(1.0, self._opacity + dt / FADE_IN)
        target = self._target_width()
        self._pill_width += (target - self._pill_width) * (1 - math.exp(-dt / 0.045))
        if abs(target - self._pill_width) < 0.5:
            self._pill_width = target

        if self._state in ("recording", "locked"):
            level = self._level if now - self._level_at < 0.25 else 0.0  # the microphone went quiet on us
            speed = 0.025 if level > self._smooth else 0.11  # jump up with the voice, sink slowly
            self._smooth += (level - self._smooth) * (1 - math.exp(-dt / speed))
            self._trail.append((now, self._smooth))
        elif self._state in ("done", "error") and not self._leaving:
            settled = self._opacity == 1.0 and self._pill_width == target and now - self._since > 0.3
            if settled:
                self._frames.stop()
        self.update()

    def _level_ago(self, seconds: float) -> float:
        when = self._last_frame - seconds
        newer = None
        for t, value in reversed(self._trail):
            if t <= when:
                if newer is None or newer[0] == t:
                    return value
                return value + (newer[1] - value) * (when - t) / (newer[0] - t)
            newer = (t, value)
        return 0.0

    def _target_width(self) -> float:
        if self._state == "recording":
            return BARS_WIDTH + 44
        if self._state == "locked":
            return BARS_WIDTH + 2 * (BUTTON + 6 + 14)
        if self._state == "processing":
            return 84.0
        if self._state == "done":
            return 56.0
        metrics = QFontMetricsF(self.font())
        return 16 + 18 + 10 + max(map(metrics.horizontalAdvance, self._lines), default=0) + 20

    # ---- painting --------------------------------------------------------------------------------

    def _pill(self) -> QRectF:
        height = PILL_HEIGHT + (16 if len(self._lines) > 1 else 0)
        return QRectF((WIDTH - self._pill_width) / 2, (HEIGHT - height) / 2, self._pill_width, height)

    def _buttons(self) -> dict[str, QRectF]:
        if self._state != "locked":
            return {}
        pill = self._pill()
        y = pill.center().y() - BUTTON / 2
        return {"cancel": QRectF(pill.left() + 6, y, BUTTON, BUTTON),
                "stop": QRectF(pill.right() - 6 - BUTTON, y, BUTTON, BUTTON)}

    def paintEvent(self, event) -> None:
        q = QPainter(self)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        q.setOpacity(self._opacity)
        pill = self._pill()
        shape = QPainterPath()
        radius = min(20.0, pill.width() / 2)
        shape.addRoundedRect(pill.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        q.setPen(QPen(HAIRLINE, 1))
        q.setBrush(BACKGROUND)
        q.drawPath(shape)
        q.setClipPath(shape)
        age = self._last_frame - self._since
        center = pill.center()
        if self._state in ("recording", "locked"):
            self._paint_bars(q, center)
            self._paint_buttons(q)
        elif self._state == "processing":
            self._paint_dots(q, center, age)
        elif self._state == "done":
            self._paint_check(q, center, age)
        else:
            self._paint_text(q, pill, age)

    def _paint_bars(self, q: QPainter, center: QPointF) -> None:
        q.setPen(Qt.PenStyle.NoPen)
        half = BARS // 2
        for i in range(BARS):
            distance = abs(i - half)
            level = self._level_ago(distance * RIPPLE) ** 0.8 * (1 - 0.075 * distance)
            height = BAR_WIDTH + (BAR_MAX - BAR_WIDTH) * level
            mix = distance / half
            q.setBrush(QColor.fromRgbF(*(a + (b - a) * mix for a, b in zip(AMBER.getRgbF()[:3], CORAL.getRgbF()[:3]))))
            x = center.x() + (i - half) * BAR_STEP - BAR_WIDTH / 2
            q.drawRoundedRect(QRectF(x, center.y() - height / 2, BAR_WIDTH, height), BAR_WIDTH / 2, BAR_WIDTH / 2)

    def _paint_buttons(self, q: QPainter) -> None:
        for name, rect in self._buttons().items():
            hot = self._hover == name
            q.setPen(Qt.PenStyle.NoPen)
            c = rect.center()
            if name == "cancel":
                q.setBrush(QColor(255, 255, 255, 60 if hot else 26))
                q.drawEllipse(rect)
                q.setPen(QPen(TEXT, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                q.drawLine(c + QPointF(-4, -4), c + QPointF(4, 4))
                q.drawLine(c + QPointF(-4, 4), c + QPointF(4, -4))
            else:
                q.setBrush(CORAL.lighter(115) if hot else CORAL)
                q.drawEllipse(rect)
                q.setBrush(QColor("#2A0F0B"))
                q.drawRoundedRect(QRectF(c.x() - 4.5, c.y() - 4.5, 9, 9), 2, 2)

    def _paint_dots(self, q: QPainter, center: QPointF, age: float) -> None:
        q.setPen(Qt.PenStyle.NoPen)
        for i in range(4):
            glow = 0.5 + 0.5 * math.cos(age * 5.0 - i * 0.9)
            color = QColor(TEAL)
            color.setAlphaF(0.30 + 0.70 * glow)
            q.setBrush(color)
            q.drawEllipse(center + QPointF((i - 1.5) * 11, 0), 2.6 + 0.7 * glow, 2.6 + 0.7 * glow)

    def _paint_check(self, q: QPainter, center: QPointF, age: float) -> None:
        points = [center + QPointF(-6.5, 0.5), center + QPointF(-2, 5), center + QPointF(7, -5)]
        drawn = min(1.0, max(0.0, age / 0.22))
        path = QPainterPath(points[0])
        path.lineTo(points[0] + (points[1] - points[0]) * min(1.0, drawn / 0.35))
        if drawn > 0.35:
            path.lineTo(points[1] + (points[2] - points[1]) * ((drawn - 0.35) / 0.65))
        q.setBrush(Qt.BrushStyle.NoBrush)
        q.setPen(QPen(TEAL, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        q.drawPath(path)

    def _paint_text(self, q: QPainter, pill: QRectF, age: float) -> None:
        mark = QPointF(pill.left() + 16 + 9, pill.center().y())
        if self._state == "loading":
            q.setBrush(Qt.BrushStyle.NoBrush)
            ring = QRectF(mark.x() - 7, mark.y() - 7, 14, 14)
            q.setPen(QPen(QColor(255, 255, 255, 50), 2.2))
            q.drawEllipse(ring)
            q.setPen(QPen(TEAL, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            q.drawArc(ring, int(-age * 300 * 16) % (360 * 16), 100 * 16)
        else:
            q.setPen(Qt.PenStyle.NoPen)
            q.setBrush(AMBER)
            q.drawEllipse(mark, 9, 9)
            q.setBrush(QColor("#2A1A05"))
            q.drawRoundedRect(QRectF(mark.x() - 1.2, mark.y() - 5, 2.4, 6.2), 1.2, 1.2)
            q.drawEllipse(mark + QPointF(0, 4), 1.4, 1.4)
        q.setPen(TEXT)
        q.setFont(self.font())
        line_height = 19.0
        top = pill.center().y() - line_height * len(self._lines) / 2
        for i, line in enumerate(self._lines):
            # The full width of the window, so rounding can never clip the last letter.
            q.drawText(QRectF(pill.left() + 44, top + i * line_height, WIDTH, line_height),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, line)

    # ---- mouse (only reaches us in "locked") -------------------------------------------------------

    def _button_at(self, pos: QPointF) -> str:
        return next((name for name, rect in self._buttons().items() if rect.contains(pos)), "")

    def mouseMoveEvent(self, event) -> None:
        self._hover = self._button_at(event.position())
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._hover else Qt.CursorShape.ArrowCursor)

    def leaveEvent(self, event) -> None:
        self._hover = ""

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._button_at(event.position())

    def mouseReleaseEvent(self, event) -> None:
        pressed, self._pressed = self._pressed, ""
        if event.button() == Qt.MouseButton.LeftButton and pressed and pressed == self._button_at(event.position()):
            (self.cancel_clicked if pressed == "cancel" else self.stop_clicked).emit()
