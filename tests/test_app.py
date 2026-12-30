from concurrent.futures import Executor, Future

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from golos.app import Controller
from golos.config import Config
from golos.history import History


class Inline(Executor):
    """Runs jobs at once, or holds them until run() when paused."""

    def __init__(self):
        self.held, self.hold = [], False

    def submit(self, fn, *a, **k):
        if self.hold:
            self.held.append((fn, a, k))
        else:
            fn(*a, **k)
        return Future()

    def run(self):
        self.hold = False
        held, self.held = self.held, []
        for fn, a, k in held:
            fn(*a, **k)

    def shutdown(self, wait=True, *, cancel_futures=False):
        pass


class FakeListener:
    def __init__(self, keys, on_press, on_release, on_cancel, on_other_key):
        self.keys, self.recording, self.running = keys, False, False
        self.press, self.release, self.esc, self.other = on_press, on_release, on_cancel, on_other_key

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def set_keys(self, keys):
        self.keys = keys

    def set_recording(self, active):
        self.recording = active


class Rig:
    def __init__(self, **cfg):
        self.now, self.inserted, self.enters, self.log, self.states = 0.0, [], 0, [], []
        self.heard, self.insert_ok, self.mic_error, self.engine_error = "Привет.", True, None, None
        self.polished, self.polish_error, self.polisher_missing = "", None, False
        self.pcm = np.zeros(16000, np.float32)
        self.pools = [Inline(), Inline(), Inline(), Inline()]
        rig = self

        class Recorder:
            def __init__(self, mic, on_level):
                rig.log.append(("mic", mic))

            def start(self):
                rig.log.append("start")
                if rig.mic_error:
                    raise RuntimeError(rig.mic_error)

            def stop(self):
                rig.log.append("stop")
                return rig.pcm

            def cancel(self):
                rig.log.append("cancel")

        class Engine:
            name = "fake"

            def __init__(self, engine_id):
                rig.log.append(("engine", engine_id))

            def load(self, progress=None):
                if rig.engine_error:
                    raise RuntimeError(rig.engine_error)

            def transcribe(self, pcm, language, hints):
                return rig.heard

        class Polisher:
            def load(self, progress=None):
                rig.log.append("polisher")
                if rig.polisher_missing:
                    raise RuntimeError("мало памяти")

            def polish(self, text, terms):
                if rig.polish_error:
                    raise RuntimeError(rig.polish_error)
                return rig.polished or text

            def close(self):
                rig.log.append("polisher closed")

        def insert(text):
            rig.inserted.append(text)
            return rig.insert_ok

        def make_listener(keys, **cb):
            self.keys = FakeListener(keys, **cb)
            return self.keys

        def enter():
            self.enters += 1

        self.history = History(":memory:")
        self.c = Controller(Config(sounds=False, **cfg), self.history, make_engine=Engine, make_recorder=Recorder,
                            make_listener=make_listener, insert_text=insert, foreground_app=lambda: "app.exe",
                            press_enter=enter, play_sound=lambda n: None, make_polisher=Polisher, clock=lambda: self.now,
                            audio_pool=self.pools[0], speech_pool=self.pools[1], insert_pool=self.pools[2], polish_pool=self.pools[3])
        self.c.overlay_state.connect(lambda s, m: self.states.append((s, m)))
        self.copied = []
        self.c.copy_requested.connect(self.copied.append)

    def hold(self, seconds):
        self.keys.press()
        self.now += seconds
        self.keys.release()

    @property
    def overlay(self):
        return self.states[-1][0]


@pytest.fixture(autouse=True)
def qt():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def rig():
    r = Rig()
    r.c.start()
    r.log.clear()
    return r


def test_hold_and_release_inserts(rig):
    rig.hold(2)
    assert rig.log == ["start", "stop"]
    assert rig.inserted == ["Привет. "]
    assert rig.overlay == "done"
    assert [(e.text, e.app) for e in rig.history.recent()] == [("Привет.", "app.exe")]
    assert not rig.keys.recording


def test_single_tap_does_nothing(rig):
    rig.hold(0.1)
    assert rig.log == ["start", "cancel"] and rig.inserted == [] and rig.overlay == "hidden"


def test_double_tap_locks_until_next_press(rig):
    rig.hold(0.1)
    rig.now += 0.2
    rig.hold(0.1)
    assert rig.c.state == "locked" and rig.overlay == "locked"
    rig.now += 30
    rig.keys.press()
    assert rig.inserted == ["Привет. "]
    rig.now += 0.1
    rig.keys.release()
    assert rig.c.state == "idle"
    rig.now += 0.1
    rig.hold(0.1)  # the stopping press must not count as the first of two taps
    assert rig.c.state == "idle"


def test_slow_taps_do_not_lock(rig):
    rig.hold(0.1)
    rig.now += 2
    rig.hold(0.1)
    assert rig.c.state == "idle"


def test_escape_cancels(rig):
    rig.keys.press()
    rig.now += 3
    rig.keys.esc()
    rig.keys.release()
    assert rig.log == ["start", "cancel"] and rig.inserted == []


def test_other_shortcut_cancels_only_early(rig):
    rig.keys.press()
    rig.now += 0.4
    rig.keys.other()
    rig.keys.release()
    assert rig.inserted == []
    rig.keys.press()
    rig.now += 5
    rig.keys.other()
    rig.keys.release()
    assert rig.inserted == ["Привет. "]


def test_failed_insert_keeps_the_text(rig):
    rig.insert_ok = False
    rig.hold(2)
    assert rig.copied == ["Привет. "] and rig.overlay == "error"
    assert len(rig.history.recent()) == 1


def test_press_enter_command(rig):
    rig.heard = "Скоро буду. Нажми энтер."
    rig.hold(2)
    assert rig.inserted == ["Скоро буду."] and rig.enters == 1
    rig.insert_ok = False
    rig.hold(2)
    assert rig.enters == 1  # never press Enter when the text did not arrive


def test_silence_and_too_short(rig):
    rig.heard = ""
    rig.hold(2)
    assert rig.inserted == [] and rig.overlay == "error"
    rig.heard, rig.pcm = "x", np.zeros(100, np.float32)
    rig.hold(2)
    assert rig.inserted == []
    assert rig.c._pending == 0


def test_microphone_error(rig):
    rig.mic_error = "Микрофон не найден"
    rig.keys.press()
    assert rig.states[-1] == ("error", "Микрофон не найден") and rig.c.state == "idle"
    rig.now += 2
    rig.keys.release()
    assert rig.c.state == "idle" and rig.inserted == [] and not rig.keys.recording


def test_recording_while_previous_is_processed(rig):
    rig.pools[1].hold = True
    rig.hold(2)
    assert rig.overlay == "processing"
    rig.pools[2].hold = True
    rig.keys.press()
    rig.pools[1].run()
    assert rig.overlay == "recording"  # the finished one must not hide the live one
    assert not rig.c._keys_free.is_set()  # and must not paste while the keys are held
    rig.now += 2
    rig.keys.release()
    assert rig.c._keys_free.is_set()
    rig.pools[2].run()
    assert rig.inserted == ["Привет. ", "Привет. "] and rig.c._pending == 0 and rig.overlay == "done"


def test_history_can_be_off():
    rig = Rig(keep_history=False)
    rig.c.start()
    rig.hold(2)
    assert rig.inserted and rig.history.recent() == []


def test_engine_failure_is_reported_and_recoverable(rig):
    rig.engine_error = "нет файла"
    rig.c.apply(Config(sounds=False, engine="other"))
    assert rig.states[-1] == ("error", "нет файла")
    rig.hold(2)
    assert rig.inserted == [] and rig.overlay == "error"
    rig.engine_error = None
    rig.c.apply(Config(sounds=False, engine="auto"))
    rig.hold(2)
    assert rig.inserted == ["Привет. "]


def test_apply_changes_only_what_changed(rig):
    rig.c.apply(Config(sounds=False, hotkey=["f9"]))
    assert rig.keys.keys == ["f9"] and rig.log == []
    rig.c.apply(Config(sounds=False, hotkey=["f9"], microphone="USB"))
    assert rig.log == [("mic", "USB")]


def test_pause(rig):
    rig.keys.press()
    rig.c.set_paused(True)
    assert not rig.keys.running and rig.c.state == "idle" and rig.log == ["start", "cancel"]
    rig.c.set_paused(False)
    rig.hold(2)
    assert rig.inserted == ["Привет. "]


def test_hotkey_is_ignored_while_settings_capture_one(rig):
    rig.c.set_hotkey_ignored(True)
    rig.hold(2)
    assert rig.log == [] and rig.inserted == []
    rig.c.set_hotkey_ignored(False)
    rig.hold(2)
    assert rig.inserted == ["Привет. "]


def test_polish_result_is_inserted_and_failure_keeps_the_words(rig):
    rig.polished = "Причёсано."
    rig.hold(2)
    rig.polish_error = "сломалось"
    rig.hold(2)
    assert rig.inserted == ["Причёсано. ", "Привет. "]


def test_polish_can_be_switched(rig):
    rig.polished = "Причёсано."
    rig.c.apply(Config(sounds=False, polish=False))
    rig.hold(2)
    assert rig.inserted == ["Привет. "] and "polisher closed" in rig.log
    rig.c.apply(Config(sounds=False, polish=True))
    rig.hold(2)
    assert rig.inserted[-1] == "Причёсано. "


def test_dictation_works_while_the_polisher_downloads():
    rig = Rig()
    rig.pools[3].hold = True
    rig.polished = "Причёсано."
    rig.c.start()
    rig.hold(2)
    assert rig.inserted == ["Привет. "]
    rig.pools[3].run()
    rig.hold(2)
    assert rig.inserted[-1] == "Причёсано. "


def test_polisher_without_its_model_is_still_used():
    rig = Rig()
    rig.polisher_missing, rig.polished = True, "Термины исправлены."
    rig.c.start()
    rig.hold(2)
    assert rig.inserted == ["Термины исправлены. "]
