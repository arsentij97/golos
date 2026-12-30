import subprocess
import sys
import wave

import numpy as np
import pytest

from golos import engine
from golos.engine import ENGINES, MAX_CHUNK, PAD, RATE, Engine, _is_hallucination, _pack


class FakeBackend:
    title = "fake"

    def __init__(self, error=None, offline_error=None):
        self.error, self.offline_error, self.calls = error, offline_error, []

    def load(self, offline, progress=None):
        failure = self.offline_error if offline else self.error
        if failure:
            raise failure

    def run(self, pcm, language, hints):
        self.calls.append((pcm.size, language, hints))
        return " текст "


@pytest.fixture
def ready(monkeypatch):
    e = Engine()
    e._backend = FakeBackend()
    monkeypatch.setattr(engine, "_speech_spans", lambda pcm: [(0, pcm.size)] if pcm.any() else [])
    return e


def noises():
    rng = np.random.default_rng(1)
    t = np.arange(4 * RATE) / RATE
    return {
        "silence": np.zeros(4 * RATE),
        "quiet hiss": rng.normal(0, 0.002, 4 * RATE),
        "loud hiss": rng.normal(0, 0.05, 4 * RATE),
        "hum": 0.05 * np.sin(2 * np.pi * 50 * t),
        "clicks": np.where(rng.random(4 * RATE) < 0.001, 0.5, 0),
        "very short": rng.normal(0, 0.01, 800),
        "empty": np.zeros(0),
    }


def test_engine_choices():
    assert next(iter(ENGINES)) == "auto"
    assert set(ENGINES) == set(engine._BACKENDS)
    assert Engine("removed-in-new-version").engine_id == "auto"


def test_noise_never_reaches_the_model():
    e = Engine()
    e._backend = FakeBackend()
    for name, pcm in noises().items():
        assert e.transcribe(pcm.astype(np.float32)) == "", name
    assert e._backend.calls == []


def test_transcribe_passes_clean_hints_and_strips(ready):
    assert ready.transcribe(np.sin(np.arange(RATE)), "ru", [" Vercel ", ""]) == "текст"
    assert ready._backend.calls == [(RATE, "ru", ["Vercel"])]


def test_transcribe_before_load():
    with pytest.raises(RuntimeError, match="не загружена"):
        Engine().transcribe(np.ones(RATE))


def test_pack_keeps_short_speech_whole():
    size = 10 * RATE
    assert _pack([(RATE, 3 * RATE), (4 * RATE, 8 * RATE)], size) == [(RATE - PAD, 8 * RATE + PAD)]
    assert _pack([(0, size)], size) == [(0, size)]
    assert _pack([], size) == []


def test_pack_ten_minutes_covers_all_speech_and_respects_the_limit():
    spans = [(s * RATE, s * RATE + 4 * RATE) for s in range(0, 600, 5)]
    chunks = _pack(spans, 600 * RATE)
    assert all(b - a <= MAX_CHUNK for a, b in chunks)
    assert all(a[1] <= b[0] for a, b in zip(chunks, chunks[1:]))
    assert all(any(a <= s and e <= b for a, b in chunks) for s, e in spans)


def test_pack_cuts_at_the_longest_pause():
    s = RATE
    spans = [(0, 10 * s), (10 * s + 5000, 18 * s), (20 * s, 24 * s), (24 * s + 5000, 40 * s)]
    chunks = _pack(spans, 40 * s)
    assert chunks[0][1] == 18 * s + PAD and chunks[1][0] == 20 * s - PAD


def test_hallucinations_need_evidence_of_silence():
    assert _is_hallucination("Продолжение следует...", no_speech=0.5, logprob=-0.4)
    assert _is_hallucination("Субтитры сделал DimaTorzok", no_speech=0.1, logprob=-0.9)
    assert not _is_hallucination("Продолжение следует", no_speech=0.05, logprob=-0.2)
    assert not _is_hallucination("Обычный текст", no_speech=0.5, logprob=-0.9)


def test_auto_falls_back_to_a_model_on_disk(monkeypatch):
    monkeypatch.setitem(engine._BACKENDS, "auto", lambda: FakeBackend(ConnectionError("no network")))
    monkeypatch.setattr(engine, "_fast", lambda: FakeBackend(offline_error=FileNotFoundError("not cached")))
    whisper = FakeBackend()
    whisper.title = "Whisper"
    monkeypatch.setattr(engine, "_Whisper", lambda: whisper)
    e = Engine()
    e.load()
    assert e.name == "Whisper"


def test_load_error_is_readable(monkeypatch):
    monkeypatch.setitem(engine._BACKENDS, "fast", lambda: FakeBackend(ConnectionError("no network")))
    with pytest.raises(RuntimeError, match="Проверьте интернет"):
        Engine("fast").load()


def test_download_progress_adds_up_and_never_goes_back():
    seen = []
    report = engine._Download(lambda done, total: seen.append((done, total)), 100)
    for size in (40, 60):
        bar = report.bar(size)
        with bar(total=size) as received, bar(total=size) as written:  # the Hub counts every file twice
            for part in (received, written):
                part.update(size // 2)
                part.update(size // 2)
        report.finish(size)
    assert seen == [(20, 100), (40, 100), (70, 100), (100, 100)]


def speak(path, text):
    """Russian speech from the voice built into Windows or macOS."""
    if sys.platform == "darwin":
        command = ["say", "-v", "Milena", "-o", str(path), "--data-format=LEI16@16000", text]
    else:
        command = ["powershell", "-NoProfile", "-Command", (
            "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
            "$s.SelectVoice('Microsoft Irina Desktop');"
            "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono');"
            f"$s.SetOutputToWaveFile('{path}', $f); $s.Speak('{text}'); $s.Dispose()"
        )]
    if subprocess.run(command, capture_output=True).returncode or not path.exists():
        pytest.skip("no Russian system voice")
    with wave.open(str(path)) as f:
        return np.frombuffer(f.readframes(f.getnframes()), np.int16).astype(np.float32) / 32768


@pytest.mark.slow
@pytest.mark.parametrize("engine_id", ["auto", "fast"])
def test_real_model(engine_id, tmp_path):
    pcm = speak(tmp_path / "a.wav", "Продолжение следует, а завтра нужно позвонить клиенту.")
    e = Engine(engine_id)
    e.load()
    text = e.transcribe(pcm).lower()
    assert "продолжение следует" in text and "позвонить клиенту" in text
    assert "позвонить клиенту" in e.transcribe(pcm * 0.01).lower()  # quiet microphone
    for name, noise in noises().items():
        assert e.transcribe(noise.astype(np.float32)) == "", name


@pytest.mark.slow
def test_terms_reach_the_text(tmp_path):
    pcm = speak(tmp_path / "a.wav", "Подключи страйп, обработай вебхук и сохрани платёж в постгрес.")
    e = Engine("auto")
    e.load()
    text = e.transcribe(pcm, "auto", ["Stripe", "webhook", "Postgres", "MegaCook"])
    assert all(term in text for term in ("Stripe", "webhook", "Postgres")) and "MegaCook" not in text
    for name, noise in noises().items():
        assert e.transcribe(noise.astype(np.float32), "auto", ["MegaCook"]) == "", name
