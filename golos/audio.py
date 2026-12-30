"""Microphone capture: whatever the device delivers in, float32 mono 16 kHz out.

The microphone is opened on start() and closed on stop(), so Windows shows its "microphone in use"
indicator only while the user is dictating. With WASAPI, opening takes about 40 ms.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from ctypes import wintypes

import av
import numpy as np
import sounddevice as sd

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
LEVEL_INTERVAL = 1 / 30
# RMS in dBFS shown as an empty / full meter. Room noise is around -65, normal speech -40..-20.
LEVEL_FLOOR_DB = -55.0
LEVEL_CEIL_DB = -15.0
# People let go of the key while still finishing the last sound, so keep listening for a moment.
TAIL_SECONDS = 0.12
BUFFER_SECONDS = 0.1  # rides out moments when speech recognition is using every CPU core
DRIVER_TIMEOUT = 5.0  # a driver that lost its device can hang

# The others are only used when WASAPI is missing or refuses to open.
_API_ORDER = ("Windows WASAPI", "MME", "Windows DirectSound")

NO_MIC = "Микрофон не найден. Подключите микрофон и попробуйте ещё раз."
OPEN_FAILED = (
    "Не удалось включить микрофон. Проверьте, что он подключён, не занят другой программой и что доступ "
    "разрешён: Параметры → Конфиденциальность и защита → Микрофон."
)

_open_streams = 0  # these two are only touched on the PortAudio thread
_devices_seen: tuple | None = None


# --- PortAudio thread ------------------------------------------------------------------------------

_ole32 = ctypes.WinDLL("ole32")
_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_ole32.CoInitializeEx.restype = ctypes.c_long


def _new_pa_thread() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(1, "golos-portaudio", initializer=_ole32.CoInitializeEx, initargs=(None, 0))


# PortAudio calls are not thread-safe, and WASAPI refuses to start on a thread without COM
# (such as the hotkey thread), so all of them run on this one.
_pa_thread = _new_pa_thread()


def _on_pa_thread(fn, *args):
    global _pa_thread
    try:
        return _pa_thread.submit(fn, *args).result(DRIVER_TIMEOUT)
    except FutureTimeout:
        log.error("microphone driver did not answer in time")
        _pa_thread = _new_pa_thread()
        raise sd.PortAudioError("microphone driver timeout") from None


# --- devices ---------------------------------------------------------------------------------------

_winmm = ctypes.WinDLL("winmm")
_winmm.waveInGetNumDevs.argtypes = []
_winmm.waveInGetNumDevs.restype = wintypes.UINT
_winmm.waveInMessage.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p]
_winmm.waveInMessage.restype = wintypes.DWORD
_WAVE_MAPPER = 0xFFFFFFFF
_DRVM_MAPPER_PREFERRED_GET = 0x2015
_DRV_QUERYFUNCTIONINSTANCEID = 0x0811
_DRV_QUERYFUNCTIONINSTANCEIDSIZE = 0x0812


def _device_fingerprint() -> tuple:
    """Identifies the connected microphones and the Windows default one."""
    ids = []
    for i in range(_winmm.waveInGetNumDevs()):
        size = wintypes.DWORD()
        _winmm.waveInMessage(i, _DRV_QUERYFUNCTIONINSTANCEIDSIZE, ctypes.addressof(size), None)
        buf = ctypes.create_unicode_buffer(size.value // 2 + 1)
        _winmm.waveInMessage(i, _DRV_QUERYFUNCTIONINSTANCEID, ctypes.addressof(buf), size.value)
        ids.append(buf.value)
    default, flags = wintypes.DWORD(), wintypes.DWORD()
    _winmm.waveInMessage(
        _WAVE_MAPPER, _DRVM_MAPPER_PREFERRED_GET, ctypes.addressof(default), ctypes.addressof(flags)
    )
    return tuple(ids), default.value


def _refresh_devices() -> None:
    """PortAudio lists devices once at startup; reload it when a microphone was plugged, unplugged or switched."""
    global _devices_seen
    now = _device_fingerprint()
    if now == _devices_seen or _open_streams:
        return
    sd._terminate()
    sd._initialize()
    _devices_seen = now


def _inputs() -> list[tuple[int, dict, str]]:
    """(index, device info, host API name) of every input, best host API first."""
    apis = [api["name"] for api in sd.query_hostapis()]
    found = [
        (i, dev, apis[dev["hostapi"]])
        for i, dev in enumerate(sd.query_devices())
        if dev["max_input_channels"] > 0 and apis[dev["hostapi"]] in _API_ORDER
    ]
    return sorted(found, key=lambda item: _API_ORDER.index(item[2]))


def list_microphones() -> list[str]:
    def query():
        _refresh_devices()
        return _inputs()

    try:
        inputs = _on_pa_thread(query)
    except sd.PortAudioError as e:
        log.warning("could not list microphones: %s", e)
        return []
    if not inputs:
        return []
    best_api = inputs[0][2]  # one host API lists every device once and, for WASAPI, with its full name
    return list(dict.fromkeys(dev["name"] for _, dev, api in inputs if api == best_api))


def _candidates(microphone: str) -> list[tuple[int, dict]]:
    """Devices to try, in order. A chosen but missing microphone falls back to the system default."""
    inputs = _inputs()
    if microphone:
        # MME cuts names to 31 characters
        chosen = [
            (i, d) for i, d, _ in inputs
            if d["name"] == microphone or (len(d["name"]) >= 30 and microphone.startswith(d["name"]))
        ]
        if chosen:
            return chosen
        log.warning("chosen microphone is not connected, using the system default")
    defaults = {api["default_input_device"] for api in sd.query_hostapis()}
    return [(i, d) for i, d, _ in inputs if i in defaults] or [(i, d) for i, d, _ in inputs]


# --- signal ----------------------------------------------------------------------------------------


def resample(pcm: np.ndarray, rate: int) -> np.ndarray:
    """Mono float32 at `rate` -> 16 kHz, low-pass filtered so nothing above 8 kHz folds back."""
    pcm = np.ascontiguousarray(pcm, dtype=np.float32)
    if rate == SAMPLE_RATE or not len(pcm):
        return pcm
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
    out = []
    for start in range(0, len(pcm), rate):
        frame = av.AudioFrame.from_ndarray(pcm[None, start:start + rate], format="flt", layout="mono")
        frame.sample_rate = rate
        out += resampler.resample(frame)
    out += resampler.resample(None)
    return np.concatenate([f.to_ndarray()[0] for f in out] or [np.zeros(0)]).astype(np.float32)


def level_from_rms(rms: float) -> float:
    db = 20 * np.log10(max(rms, 1e-9))
    return float(np.clip((db - LEVEL_FLOOR_DB) / (LEVEL_CEIL_DB - LEVEL_FLOOR_DB), 0.0, 1.0))


# --- recorder --------------------------------------------------------------------------------------


class Recorder:
    def __init__(self, microphone: str = "", on_level: Callable[[float], None] | None = None):
        self.microphone = microphone
        self.on_level = on_level
        self._lock = threading.RLock()
        self._stream = None
        self._rate = SAMPLE_RATE
        self._blocks: list[np.ndarray] = []

    def start(self) -> None:
        with self._lock:
            self.cancel()
            try:
                self._stream = _on_pa_thread(self._open_first_working)
            except sd.PortAudioError as e:
                raise RuntimeError(OPEN_FAILED) from e

    def _open_first_working(self):
        global _open_streams
        _refresh_devices()
        candidates = _candidates(self.microphone)
        if not candidates:
            raise RuntimeError(NO_MIC)
        for index, dev in candidates:
            try:
                stream = self._open(index, dev)
                _open_streams += 1
                return stream
            except sd.PortAudioError as e:
                error = e
                log.warning("could not open microphone #%d: %s", index, e)
        raise error

    def _open(self, index: int, dev: dict):
        rate = int(dev["default_samplerate"])
        blocks: list[np.ndarray] = []
        energy, count = 0.0, 0

        def callback(data, frames, _time, _status):
            nonlocal energy, count
            mono = data.mean(axis=1)
            blocks.append(mono)
            if self.on_level is None:
                return
            energy += float(np.dot(mono, mono))
            count += frames
            if count >= rate * LEVEL_INTERVAL:
                level = level_from_rms((energy / count) ** 0.5)
                energy, count = 0.0, 0
                try:
                    self.on_level(level)
                except Exception:  # an error here would silently end the recording
                    log.exception("on_level failed")

        stream = sd.InputStream(
            device=index, samplerate=rate, channels=dev["max_input_channels"], dtype="float32",
            latency=BUFFER_SECONDS, callback=callback,
        )
        self._rate, self._blocks = rate, blocks
        try:
            stream.start()
        except sd.PortAudioError:
            stream.close()
            raise
        return stream

    def stop(self) -> np.ndarray:
        """Blocks for TAIL_SECONDS. If the microphone was unplugged, returns what was captured before that."""
        with self._lock:
            if self._stream is None:
                return np.zeros(0, np.float32)
            time.sleep(TAIL_SECONDS)
            self._close()
            blocks, self._blocks = self._blocks, []
            return resample(np.concatenate(blocks), self._rate) if blocks else np.zeros(0, np.float32)

    def cancel(self) -> None:
        with self._lock:
            if self._stream is not None:
                self._close()
            self._blocks = []

    def _close(self) -> None:
        stream, self._stream = self._stream, None

        def close():
            global _open_streams
            for step in (stream.stop, stream.close):
                try:
                    step()
                except sd.PortAudioError as e:  # unplugged
                    log.warning("microphone closed with an error: %s", e)
            _open_streams -= 1

        try:
            _on_pa_thread(close)
        except sd.PortAudioError:
            pass  # already logged; what was recorded so far is still good
