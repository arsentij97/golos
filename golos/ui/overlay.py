"""The small pill above the taskbar that shows what dictation is doing.

It must never take focus from the user's app, so it is a no-activate tool window, and mouse clicks fall
through it except in the hands-free state, where it has buttons.
"""
from __future__ import annotations

import math
import time
from collections import deque

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen, QScreen
from PySide6.QtWidgets import QWidget

from . import native, progress

STATES = ("hidden", "loading", "recording", "locked", "processing", "done", "error")
DONE_SECONDS, ERROR_SECONDS = 0.7, 4.0
LOADING_SECONDS = 6.0  # loading may take minutes: say so, then get out of the way
STALE_PROGRESS = 10.0  # a download that has been silent this long is over or stuck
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


def _find_screen(origin: tuple[int, int] | None, screens: list[QScreen], primary: QScreen) -> QScreen:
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
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle("Golos")
        self.setFixedSize(WIDTH, HEIGHT)
        font = QFont(native.FONT) if native.FONT else QFont()
        font.setPixelSize(14)
        self.setFont(font)

        self._state = "hidden"
        self._message = ""
        self._lines: list[str] = []
        self._progress = (0.0, 0.0)
        self._progress_at = float("-inf")
        self._user_app = None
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
        self._message = message
        self._update_text()

        if before == "hidden" or state == "recording":
            self._place()
            self._user_app = native.active_app()
        if before == "hidden":
            self._pill_width = self._target_width() * 0.8
        if not self.isVisible():
            self.show()
        native.pin_overlay(self, clickable=state == "locked")
        seconds = {"done": DONE_SECONDS, "error": ERROR_SECONDS, "loading": LOADING_SECONDS,
                   "processing": LOADING_SECONDS if self._downloading() else 0}.get(state, 0)
        if seconds:
            self._hold.start(int(seconds * 1000))
        self._last_frame = now
        self._frames.start()
        self.update()

    def set_level(self, level: float) -> None:
        self._level = min(1.0, max(0.0, level))
        self._level_at = self._clock()

    def set_progress(self, done: float, total: float) -> None:
        """Bytes of a model download. Never brings a hidden pill back."""
        self._progress, self._progress_at = (done, total), self._clock()
        if self._state in ("loading", "processing"):
            self._update_text()
            if self._downloading() and not self._hold.isActive() and not self._leaving:
                self._hold.start(int(LOADING_SECONDS * 1000))

    def _downloading(self) -> bool:
        done, total = self._progress
        return self._clock() - self._progress_at < STALE_PROGRESS and (done < total or total <= 0)

    def _update_text(self) -> None:
        text = self._message
        if not text and self._state in ("loading", "processing") and self._downloading():
            text = f"Скачиваю модель · {progress.describe(*self._progress)}"
        elif not text:
            text = {"loading": "Загружаю модель…", "error": "Не получилось. Попробуйте ещё раз"}.get(self._state, "")
        self._lines = _wrap(text, QFontMetricsF(self.font()), MAX_TEXT)

    # ---- window ----------------------------------------------------------------------------------

    def _place(self) -> None:
        screen = _find_screen(native.active_screen_corner(), QGuiApplication.screens(), QGuiApplication.primaryScreen())
        self.setScreen(screen)
        self.setGeometry(_place_on(screen.availableGeometry()))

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
            if self._state == "locked":
                self._follow_pointer()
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
        if self._state == "processing" and not self._lines:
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
        elif self._state == "processing" and not self._lines:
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
        if self._state != "error":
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

    def _follow_pointer(self) -> None:
        # Polled, because an inactive app does not always get mouse moves.
        pos = QPointF(self.mapFromGlobal(QCursor.pos()))
        hover = self._button_at(pos)
        if hover != self._hover:
            self._hover = hover
            self.setCursor(Qt.CursorShape.PointingHandCursor if hover else Qt.CursorShape.ArrowCursor)
        native.set_click_through(self, not self._pill().contains(pos))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._button_at(event.position())

    def mouseReleaseEvent(self, event) -> None:
        pressed, self._pressed = self._pressed, ""
        if event.button() == Qt.MouseButton.LeftButton and pressed and pressed == self._button_at(event.position()):
            native.give_focus_back(self._user_app)
            (self.cancel_clicked if pressed == "cancel" else self.stop_clicked).emit()
