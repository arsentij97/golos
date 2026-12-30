import threading

import numpy as np
import pytest
import sounddevice as sd

from golos import audio

APIS = [{"name": n, "default_input_device": d} for n, d in
        [("MME", 0), ("Windows DirectSound", 2), ("Windows WASAPI", 3), ("Windows WDM-KS", 5)]]


def device(name, api, rate=48000, inputs=2):
    return {"name": name, "hostapi": api, "default_samplerate": float(rate), "max_input_channels": inputs}


LONG = "Микрофон (Очень длинное название устройства)"
DEVICES = [
    device(LONG[:31], 0, 44100), device("Колонки", 2, inputs=0), device(LONG, 1, 44100),
    device(LONG, 2), device("USB Mic", 2, 16000, 1), device("raw pin", 3, 44100),
]


class FakeStream:
    broken = set()
    opened = []

    def __init__(self, device, samplerate, channels, dtype, latency, callback):
        self.device, self.rate, self.channels, self.callback = device, samplerate, channels, callback
        self.closed = False

    def start(self):
        if self.device in self.broken:
            raise sd.PortAudioError("busy")
        self.opened.append(self)

    def stop(self): pass
    def close(self): self.closed = True

    def feed(self, seconds, amplitude=0.1):
        t = np.arange(int(self.rate * seconds)) / self.rate
        x = np.repeat((amplitude * np.sin(2 * np.pi * 440 * t)).astype("f4")[:, None], self.channels, 1)
        for i in range(0, len(x), 480):
            self.callback(x[i:i + 480], len(x[i:i + 480]), None, None)


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(sd, "query_hostapis", lambda: APIS)
    monkeypatch.setattr(sd, "query_devices", lambda: DEVICES)
    monkeypatch.setattr(sd, "InputStream", FakeStream)
    monkeypatch.setattr(audio.system, "API_ORDER", ("Windows WASAPI", "MME", "Windows DirectSound"))
    monkeypatch.setattr(audio.system, "check_access", lambda: None)
    monkeypatch.setattr(audio, "_refresh_devices", lambda: None)
    monkeypatch.setattr(audio, "TAIL_SECONDS", 0)
    FakeStream.broken, FakeStream.opened = set(), []
    return FakeStream


def test_microphones_are_listed_once_with_full_names(fake):
    assert audio.list_microphones() == [LONG, "USB Mic"]


def test_no_microphone(fake, monkeypatch):
    monkeypatch.setattr(sd, "query_devices", lambda: [device("Колонки", 2, inputs=0)])
    assert audio.list_microphones() == []
    with pytest.raises(RuntimeError, match="Микрофон не найден"):
        audio.Recorder().start()


@pytest.mark.parametrize("name, expected", [("", 3), ("USB Mic", 4), (LONG, 3), ("вынули", 3)])
def test_device_choice(fake, name, expected):
    r = audio.Recorder(name)
    r.start()
    assert fake.opened[-1].device == expected
    r.cancel()


def test_falls_back_to_another_api_then_fails_in_russian(fake):
    fake.broken = {3}
    r = audio.Recorder()
    r.start()
    assert fake.opened[-1].device == 0
    r.cancel()
    fake.broken = {0, 2, 3}
    with pytest.raises(RuntimeError, match="Не удалось включить микрофон"):
        r.start()
    assert len(r.stop()) == 0


def test_records_mono_16k_and_reports_level(fake):
    levels = []
    r = audio.Recorder(on_level=levels.append)
    r.start()
    fake.opened[-1].feed(1.0)
    pcm = r.stop()
    assert pcm.dtype == np.float32 and pcm.ndim == 1 and abs(len(pcm) - 16000) <= 16
    assert abs(np.abs(pcm[1000:-1000]).max() - 0.1) < 0.002
    assert 20 <= len(levels) <= 31 and all(0.6 < v < 0.9 for v in levels)
    assert fake.opened[-1].closed


def test_edge_cases(fake):
    r = audio.Recorder(on_level=lambda _: 1 / 0)
    assert len(r.stop()) == 0  # never started
    r.cancel()
    r.start()
    assert len(r.stop()) == 0  # nothing arrived yet
    r.start()
    fake.opened[-1].feed(0.01)
    assert 0 < len(r.stop()) <= 170
    r.start()
    fake.opened[-1].feed(0.2)  # the failing on_level must not matter
    r.cancel()
    assert len(r.stop()) == 0
    r.start()
    first = fake.opened[-1]
    first.feed(0.5)
    r.start()  # starting again drops the unfinished recording
    assert first.closed and len(r.stop()) == 0


def test_unplugged_while_recording(fake, monkeypatch):
    def fail(self): raise sd.PortAudioError("device lost")
    r = audio.Recorder()
    r.start()
    fake.opened[-1].feed(0.5)
    monkeypatch.setattr(fake, "stop", fail)
    monkeypatch.setattr(fake, "close", fail)
    assert abs(len(r.stop()) - 8000) <= 16
    assert audio._open_streams == 0


def test_hanging_driver(fake, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(audio, "DRIVER_TIMEOUT", 0.1)
    monkeypatch.setattr(fake, "stop", lambda self: release.wait(5))
    r = audio.Recorder()
    r.start()
    fake.opened[-1].feed(0.5)
    assert abs(len(r.stop()) - 8000) <= 16
    monkeypatch.setattr(fake, "stop", lambda self: None)
    r.start()
    r.cancel()
    release.set()


@pytest.mark.parametrize("rate", [8000, 22050, 44100, 48000, 96000])
def test_resample_keeps_speech_and_removes_the_rest(rate):
    t = np.arange(rate) / rate
    def loudness(freq):
        out = audio.resample(np.sin(2 * np.pi * freq * t).astype("f4"), rate)
        assert abs(len(out) - 16000) <= 1
        return out[1000:-1000].std() / 0.7071
    assert loudness(1000) == pytest.approx(1, abs=0.01)
    if rate > 24000:
        assert loudness(11000) < 0.001


def test_level_range():
    assert audio.level_from_rms(0) == 0
    assert audio.level_from_rms(0.0005) == 0  # room noise
    assert 0.4 < audio.level_from_rms(0.03) < 0.8  # normal speech
    assert audio.level_from_rms(1) == 1
