"""Wires hotkey -> microphone -> recognizer -> text -> cursor, and owns the state machine."""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from concurrent.futures import Executor, ThreadPoolExecutor
from logging.handlers import RotatingFileHandler

from PySide6.QtCore import QObject, QTimer, Signal

from .config import DATA_DIR, Config
from .history import History
from .text import process

log = logging.getLogger("golos")

TAP_SECONDS = 0.30  # shorter holds are taps, not dictation
DOUBLE_TAP_SECONDS = 0.45  # max pause between the two taps
SHORTCUT_SECONDS = 1.0  # another key this early means the user wanted e.g. Ctrl+Win+Left
MAX_RECORDING_SECONDS = 600
MIN_SAMPLES = 16000 * 3 // 10

IDLE, HOLDING, LOCKED = "idle", "holding", "locked"


class Controller(QObject):
    """Lives on the GUI thread. Slow work runs on single-thread executors, which also keeps results in order."""

    overlay_state = Signal(str, str)
    level = Signal(float)
    status = Signal(str)
    entry_added = Signal()
    copy_requested = Signal(str)

    # Hops from other threads onto the GUI thread.
    _pressed = Signal(float)
    _released = Signal(float)
    _cancelled = Signal()
    _other_key = Signal(float)
    _mic_failed = Signal(int, str)
    _captured = Signal(object, object)
    _recognized = Signal(str)
    _recognize_failed = Signal(str)
    _inserted = Signal(str, str, bool)
    _engine_ready = Signal(str)
    _engine_failed = Signal(str)

    def __init__(self, cfg: Config, history: History, *, make_engine, make_recorder, make_listener, insert_text,
                 foreground_app, press_enter, play_sound, audio_pool: Executor | None = None,
                 speech_pool: Executor | None = None, insert_pool: Executor | None = None, clock=time.monotonic):
        super().__init__()
        self.cfg, self.history = cfg, history
        self._make_engine, self._make_recorder = make_engine, make_recorder
        self._insert_text, self._foreground_app, self._press_enter = insert_text, foreground_app, press_enter
        self._play_sound, self._clock = play_sound, clock
        self._audio = audio_pool or ThreadPoolExecutor(1, "audio")
        self._speech = speech_pool or ThreadPoolExecutor(1, "speech")
        self._insert = insert_pool or ThreadPoolExecutor(1, "insert")

        self.state = IDLE
        self._paused = False
        self._ignore_hotkey = False
        self._session = 0
        self._pressed_at = 0.0
        self._last_tap = float("-inf")
        self._pending = 0  # utterances recognized or inserted right now
        self._engine = None  # touched only on the speech thread
        self._recorder = make_recorder(cfg.microphone, self.level.emit)
        # Cleared while the talk keys are held: pasting then would turn into Ctrl+Win+V.
        self._keys_free = threading.Event()
        self._keys_free.set()

        self._limit = QTimer(self, singleShot=True, interval=MAX_RECORDING_SECONDS * 1000)
        self._limit.timeout.connect(self.finish)

        self._pressed.connect(self._on_press)
        self._released.connect(self._on_release)
        self._cancelled.connect(self.cancel)
        self._other_key.connect(self._on_other_key)
        self._mic_failed.connect(self._on_mic_failed)
        self._captured.connect(self._on_captured)
        self._recognized.connect(self._on_recognized)
        self._recognize_failed.connect(self._on_recognize_failed)
        self._inserted.connect(self._on_inserted)
        self._engine_ready.connect(self._on_engine_ready)
        self._engine_failed.connect(self._on_engine_failed)

        self._listener = make_listener(
            cfg.hotkey,
            on_press=lambda: self._pressed.emit(self._clock()),
            on_release=lambda: self._released.emit(self._clock()),
            on_cancel=self._cancelled.emit,
            on_other_key=lambda: self._other_key.emit(self._clock()),
        )

    # ---- lifecycle -------------------------------------------------------------------------------

    def start(self) -> None:
        self._load_engine()
        self._listener.start()

    def shutdown(self) -> None:
        self.cancel()
        self._listener.stop()
        self._keys_free.set()
        for pool in (self._audio, self._speech, self._insert):
            pool.shutdown(wait=False, cancel_futures=True)

    def set_paused(self, paused: bool) -> None:
        if paused == self._paused:
            return
        self._paused = paused
        if paused:
            self.cancel()
            self._listener.stop()
        else:
            self._listener.start()
        self.status.emit("Пауза" if paused else "Готов")

    def set_hotkey_ignored(self, ignored: bool) -> None:
        """While settings capture a new hotkey. The listener stays on: it keeps the Start menu closed."""
        self._ignore_hotkey = ignored
        if ignored:
            self.cancel()

    def apply(self, cfg: Config) -> None:
        old, self.cfg = self.cfg, cfg
        if cfg.hotkey != old.hotkey:
            self.cancel()
            self._listener.set_keys(cfg.hotkey)
        if cfg.microphone != old.microphone:
            self.cancel()
            self._recorder = self._make_recorder(cfg.microphone, self.level.emit)
        if cfg.engine != old.engine:
            self._load_engine()

    def _load_engine(self) -> None:
        self.status.emit("Загружаю модель…")
        if self.state == IDLE:
            self.overlay_state.emit("loading", "")
        engine_id = self.cfg.engine

        def load():
            try:
                self._engine = None  # free the old model before loading the next one
                engine = self._make_engine(engine_id)
                engine.load()
                self._engine = engine
                self._engine_ready.emit(engine.name)
            except Exception as e:
                log.exception("engine load failed")
                self._engine_failed.emit(str(e) or type(e).__name__)

        self._speech.submit(load)

    def _on_engine_ready(self, name: str) -> None:
        log.info("engine ready: %s", name)
        self.status.emit("Пауза" if self._paused else "Готов")
        self._refresh_idle_overlay()

    def _on_engine_failed(self, message: str) -> None:
        self.status.emit("Модель не загрузилась")
        self.overlay_state.emit("error", message)

    # ---- hotkey ----------------------------------------------------------------------------------

    def _on_press(self, at: float) -> None:
        if self._paused or self._ignore_hotkey:
            return
        if self.state == LOCKED:
            self.finish()
            self._pressed_at = float("-inf")  # the release that follows is not a tap
            return
        if self.state == HOLDING:
            return
        self._pressed_at = at
        self._begin()

    def _on_release(self, at: float) -> None:
        if self.state != HOLDING:
            self._keys_free.set()
            return
        if at - self._pressed_at >= TAP_SECONDS:
            self._last_tap = float("-inf")
            self.finish()
        elif self.cfg.double_tap and self._pressed_at - self._last_tap <= DOUBLE_TAP_SECONDS:
            self._last_tap = float("-inf")
            self.state = LOCKED
            self._keys_free.set()
            self.overlay_state.emit("locked", "")
        else:
            self._last_tap = at
            self.cancel()

    def _on_other_key(self, at: float) -> None:
        if self.state == HOLDING and at - self._pressed_at <= SHORTCUT_SECONDS:
            self._last_tap = float("-inf")
            self.cancel()

    # ---- recording -------------------------------------------------------------------------------

    def _begin(self) -> None:
        self.state = HOLDING
        self._keys_free.clear()
        self._session += 1
        session, recorder = self._session, self._recorder

        def start():
            try:
                recorder.start()
            except Exception as e:
                log.exception("microphone failed")
                self._mic_failed.emit(session, str(e) or type(e).__name__)

        self._listener.set_recording(True)
        self._limit.start()
        self.overlay_state.emit("recording", "")
        if self.cfg.sounds:
            self._play_sound("start")
        self._audio.submit(start)  # last: a failure must find everything above in place to undo

    def _end(self) -> None:
        self.state = IDLE
        self._limit.stop()
        self._listener.set_recording(False)
        self._keys_free.set()

    def _on_mic_failed(self, session: int, message: str) -> None:
        if session == self._session and self.state != IDLE:
            self._end()
            self.overlay_state.emit("error", message)

    def cancel(self) -> None:
        if self.state == IDLE:
            return
        self._end()
        self._audio.submit(self._recorder.cancel)
        self._refresh_idle_overlay()

    def finish(self) -> None:
        if self.state == IDLE:
            return
        self._end()
        self._pending += 1
        self.overlay_state.emit("processing", "")
        recorder = self._recorder

        def stop():
            try:
                self._captured.emit(recorder.stop(), None)
            except Exception as e:
                log.exception("recording failed")
                self._captured.emit(None, str(e) or type(e).__name__)

        self._audio.submit(stop)
        if self.cfg.sounds:
            self._play_sound("stop")

    # ---- recognition and insertion ---------------------------------------------------------------

    def _on_captured(self, pcm, error) -> None:
        if error is not None:
            self._on_recognize_failed(error)
            return
        if len(pcm) < MIN_SAMPLES:
            self._done_with_nothing()
            return
        language, hints = self.cfg.language, list(self.cfg.dictionary)

        def recognize():
            try:
                if self._engine is None:
                    raise RuntimeError("Модель не загружена. Выберите другую в настройках.")
                began = time.perf_counter()
                text = self._engine.transcribe(pcm, language, hints)
                # Timings only: dictated text never goes to the log.
                log.info("recognized %.1fs of audio in %.2fs", len(pcm) / 16000, time.perf_counter() - began)
                self._recognized.emit(text)
            except Exception as e:
                log.exception("recognition failed")
                self._recognize_failed.emit(str(e) or type(e).__name__)

        self._speech.submit(recognize)

    def _on_recognized(self, raw: str) -> None:
        result = process(raw, self.cfg)
        if not result.text and not result.press_enter:
            self._done_with_nothing()
            return

        def insert():
            self._keys_free.wait()
            app, ok = "", False
            try:
                app = self._foreground_app()
                ok = self._insert_text(result.text) if result.text else True
                if ok and result.press_enter:
                    self._press_enter()
            except Exception:
                log.exception("insert failed")
            self._inserted.emit(result.text, app, ok)

        self._insert.submit(insert)

    def _on_recognize_failed(self, message: str) -> None:
        self._pending -= 1
        if self.state == IDLE:
            self.overlay_state.emit("error", message)

    def _on_inserted(self, text: str, app: str, ok: bool) -> None:
        self._pending -= 1
        if text and self.cfg.keep_history:
            self.history.add(text, app)
            self.entry_added.emit()
        if not ok:
            self.copy_requested.emit(text)
            if self.state == IDLE:
                self.overlay_state.emit("error", "Не смог вставить. Текст скопирован, нажмите Ctrl+V")
        elif self.state == IDLE:
            self.overlay_state.emit("processing" if self._pending else "done", "")

    def _done_with_nothing(self) -> None:
        self._pending -= 1
        if self.state == IDLE:
            if self._pending:
                self.overlay_state.emit("processing", "")
            else:
                self.overlay_state.emit("error", "Ничего не услышал")

    def _refresh_idle_overlay(self) -> None:
        if self.state == IDLE:
            self.overlay_state.emit("processing" if self._pending else "hidden", "")


def _setup_logging() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # pythonw has no console: libraries that print progress would crash on a None stream.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    handler = RotatingFileHandler(DATA_DIR / "golos.log", maxBytes=500_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    sys.excepthook = lambda *exc: log.critical("unhandled", exc_info=exc)


def main() -> int:
    _setup_logging()
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setApplicationName("Golos")
    app.setQuitOnLastWindowClosed(False)

    # A second launch just opens the settings of the first one.
    address = "golos-" + os.environ.get("USERNAME", "user")
    probe = QLocalSocket()
    probe.connectToServer(address)
    if probe.waitForConnected(300):
        probe.write(b"settings")
        probe.waitForBytesWritten(300)
        return 0
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    server.listen(address)

    from . import sounds
    from .audio import Recorder
    from .engine import Engine
    from .hotkey import KEY_NAMES, HotkeyListener
    from .inject import foreground_app, insert_text, press_enter, wait_for_restore
    from .ui.overlay import Overlay
    from .ui.settings import SettingsWindow
    from .ui.tray import Tray

    first_run = not (DATA_DIR / "config.json").exists()
    cfg, history = Config.load(), History()
    if not cfg.hotkey or any(key not in KEY_NAMES for key in cfg.hotkey):
        log.warning("bad hotkey in the config, using the default")
        cfg.hotkey = Config().hotkey
    controller = Controller(cfg, history, make_engine=Engine, make_recorder=Recorder, make_listener=HotkeyListener,
                            insert_text=insert_text, foreground_app=foreground_app, press_enter=press_enter,
                            play_sound=sounds.play)
    overlay, tray = Overlay(), Tray()
    window: SettingsWindow | None = None

    def open_settings():
        nonlocal window
        if window is None:
            window = SettingsWindow(controller.cfg, history)
            window.saved.connect(save)
            window.capturing_hotkey.connect(controller.set_hotkey_ignored)
            controller.entry_added.connect(window.refresh_history)
        window.show()
        window.raise_()
        window.activateWindow()

    def save(new: Config):
        new.save()
        controller.apply(new)

    controller.overlay_state.connect(overlay.set_state)
    controller.overlay_state.connect(tray.set_state)
    controller.level.connect(overlay.set_level)
    controller.status.connect(tray.set_status)
    controller.copy_requested.connect(app.clipboard().setText)
    overlay.cancel_clicked.connect(controller.cancel)
    overlay.stop_clicked.connect(controller.finish)
    tray.open_settings.connect(open_settings)
    tray.toggle_pause.connect(controller.set_paused)
    tray.quit_requested.connect(app.quit)
    server.newConnection.connect(lambda: (server.nextPendingConnection().deleteLater(), open_settings()))
    app.aboutToQuit.connect(controller.shutdown)

    tray.show()
    controller.start()
    if first_run:
        cfg.save()
        open_settings()
    code = app.exec()
    history.close()
    wait_for_restore()
    logging.shutdown()
    # A model may still be loading or running on a worker thread; do not hang on exit waiting for it.
    os._exit(code)


if __name__ == "__main__":
    raise SystemExit(main())
