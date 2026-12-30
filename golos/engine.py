"""Local speech recognition.

Measured on an i5-10400F, 9 s of speech: GigaAM Multilingual v2 0.6 s, GigaAM v4 0.3 s, Whisper turbo 7 s.
GigaAM gets the user's terms while it decodes (hotwords.py, about 0.1 s more). Qwen3-ASR was tried on the GPU and dropped:
it was slower and wrote fewer terms correctly, even with the same list as context.
Models are downloaded once into the Hugging Face cache; after that no network is used.
"""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterable
from pathlib import Path

import numpy as np

from . import hotwords
from .terms import PROMPT_TERMS

log = logging.getLogger(__name__)

RATE = 16000

ENGINES: dict[str, str] = {
    "auto": "Авто: русский, английский и ваши термины (рекомендуется)",
    "fast": "Быстрый: в основном русский, меньше памяти",
    "whisper": "Whisper: другая модель, ждать около 7 секунд",
}

Progress = Callable[[int, int], None]

# Terms people also say as normal Russian words ("задеплой", "коммит"): pushing the English spelling only does harm.
_RUSSIAN_TOO = {"prompt", "agent", "token", "skill", "commit", "push", "release", "deploy", "bug", "fix", "feature",
                "refactoring", "debug", "log", "test", "production"}

# Longer input makes the encoders use much more memory without better text.
MAX_CHUNK = 28 * RATE
PAD = RATE // 2  # audio kept around detected speech, so quiet word edges survive

# Whisper invents these on noise. Real speech can contain them too, so they are only dropped
# together with evidence that there was no clear speech (see _is_hallucination).
_HALLUCINATIONS = re.compile(
    r"продолжение следует|субтитры (сделал|создавал|делал|подогнал)|редактор субтитров|корректор [а-я]\.|dimatorzok"
    r"|спасибо за (просмотр|внимание)|подписывайтесь на канал|thanks? (you )?for watching|subtitles by|amara\.org",
    re.IGNORECASE,
)


def _threads() -> int:
    """Physical cores: faster than using every hyperthread, and leaves the PC responsive."""
    return max(1, min(8, (os.cpu_count() or 4) // 2))


def _speech_spans(pcm: np.ndarray) -> list[tuple[int, int]]:
    """Sample ranges that contain speech (Silero VAD, shipped inside faster-whisper)."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    loudness = float(np.percentile(np.abs(pcm), 99.5)) if pcm.size else 0.0
    if loudness < 1e-4:
        return []
    # Quiet microphones: the detector works better near normal volume.
    boosted = np.clip(pcm * min(50.0, 0.3 / loudness), -1, 1) if loudness < 0.3 else pcm
    options = VadOptions(
        threshold=0.5,  # hiss reaches 0.4, speech 0.95 and more
        neg_threshold=0.2,  # once started, keep quiet syllables
        min_speech_duration_ms=60,
        min_silence_duration_ms=300,
        max_speech_duration_s=MAX_CHUNK / RATE - 1,
        speech_pad_ms=0,
    )
    return [(s["start"], min(s["end"], pcm.size)) for s in get_speech_timestamps(boosted, options)]


def _pack(spans: list[tuple[int, int]], size: int, limit: int = MAX_CHUNK) -> list[tuple[int, int]]:
    """Join speech spans into chunks of at most `limit` samples, cutting at the longest pauses."""
    chunks = []
    room = limit - 2 * PAD
    i = 0
    while i < len(spans):
        start = spans[i][0]
        last = i
        while last + 1 < len(spans) and spans[last + 1][1] - start <= room:
            last += 1
        if last + 1 < len(spans):
            # Prefer a real pause in the second half of the chunk to the last possible cut.
            late = [k for k in range(i, last + 1) if spans[k][1] - start >= room // 2] or [last]
            last = max(late, key=lambda k: (spans[k + 1][0] - spans[k][1], k))
        before = PAD if i == 0 else min(PAD, (start - spans[i - 1][1]) // 2)
        after = PAD if last + 1 == len(spans) else min(PAD, (spans[last + 1][0] - spans[last][1]) // 2)
        chunks.append((max(0, start - before), min(size, spans[last][1] + after)))
        i = last + 1
    return chunks


def _is_hallucination(text: str, no_speech: float, logprob: float) -> bool:
    if no_speech > 0.6 and logprob < -0.5:
        return True
    return bool(_HALLUCINATIONS.search(text)) and (no_speech > 0.3 or logprob < -0.7)


def _fetch(repo: str, revision: str, files: list[str], offline: bool, progress: Progress | None = None) -> Path:
    """Folder with the model files. The cache is always tried first, without touching the network."""
    from huggingface_hub import get_hf_file_metadata, hf_hub_download, hf_hub_url
    from huggingface_hub.errors import LocalEntryNotFoundError

    path, missing = "", []
    for name in files:
        try:
            path = hf_hub_download(repo, name, revision=revision, local_files_only=True)
        except LocalEntryNotFoundError:
            if offline:
                raise
            missing.append(name)
    if missing:
        log.info("downloading %s: %s", repo, missing)
        sizes = [get_hf_file_metadata(hf_hub_url(repo, name, revision=revision), token=False).size or 0
                 for name in missing]
        report = _Download(progress or (lambda done, total: None), sum(sizes))
        for name, size in zip(missing, sizes):
            path = hf_hub_download(repo, name, revision=revision, token=False, tqdm_class=report.bar(size))
            report.finish(size)
    return Path(path).parent


class _Download:
    """Turns huggingface_hub's console progress bars (several per file) into one total that only grows."""

    def __init__(self, progress: Progress, total: int):
        self.progress, self.total = progress, total
        self.finished = self.shown = 0

    def _show(self, done: int) -> None:
        if done > self.shown:
            self.shown = done
            self.progress(done, self.total)

    def finish(self, size: int) -> None:
        self.finished += size
        self._show(self.finished)

    def bar(self, size: int):
        from tqdm.auto import tqdm

        report = self

        class Bar(tqdm):
            def __init__(self, *args, **kwargs):
                kwargs.pop("name", None)
                kwargs["disable"] = True  # there is no console under pythonw
                super().__init__(*args, **kwargs)
                self.bytes = kwargs.get("initial") or 0

            def update(self, n=1):
                self.bytes += n or 0
                report._show(report.finished + min(int(self.bytes), size))

        return Bar


class _Gigaam:
    def __init__(self, title: str, model: str, repo: str, revision: str, prefix: str, multilingual: bool):
        self.title, self.model, self.repo, self.revision = title, model, repo, revision
        self.files = ["config.json", f"{prefix}_e2e_vocab.txt", f"{prefix}_encoder.int8.onnx",
                      f"{prefix}_e2e_decoder.int8.onnx", f"{prefix}_e2e_joint.int8.onnx"]
        self.multilingual = multilingual
        self._asr = None
        self._terms: tuple[list[str], hotwords.Hotwords] | None = None

    def load(self, offline: bool, progress: Progress | None = None) -> None:
        folder = _fetch(self.repo, self.revision, self.files, offline, progress)

        import onnx_asr
        import onnxruntime as rt

        options = rt.SessionOptions()
        options.intra_op_num_threads = _threads()
        options.inter_op_num_threads = 1
        # Spinning worker threads cost twice the CPU time and were not faster.
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self._asr = onnx_asr.load_model(self.model, path=folder, quantization="int8", sess_options=options,
                                        providers=["CPUExecutionProvider"])
        # The decoder networks are tiny and run hundreds of times: handing them to several threads only adds waiting.
        single = rt.SessionOptions()
        single.intra_op_num_threads = single.inter_op_num_threads = 1
        self._asr.asr._decoder, self._asr.asr._joiner = (
            rt.InferenceSession(str(folder / name), single, providers=["CPUExecutionProvider"]) for name in self.files[3:])

    def run(self, pcm: np.ndarray, language: str, hints: list[str]) -> str:
        # Plain "ru" spells English words in Cyrillic and is no better on Russian, so it gets the mixed mode too.
        options = {"language": "en" if language == "en" else "ru-en"} if self.multilingual else {}
        if not hints:
            return self._asr.recognize(pcm, sample_rate=RATE, **options)
        asr = self._asr.asr
        if self._terms is None or self._terms[0] != hints:
            self._terms = hints, hotwords.Hotwords(*_split_terms(hints), asr._vocab)
        words = self._terms[1]
        encoded, lengths = asr._encode(*asr._preprocessor(pcm[None], np.array([pcm.size])), **options)
        ids = hotwords.decode(encoded[0], int(lengths[0]), asr._decoder, asr._joiner, asr._blank_idx, words,
                              max_symbols=asr._max_tokens_per_step)
        return words.respell("".join(asr._vocab[i] for i in ids).strip())


def _split_terms(hints: Iterable[str]) -> tuple[list[str], list[str]]:
    """(terms with the full bonus, ordinary English words with half of it)"""
    known = set(PROMPT_TERMS)
    full, common = [], []
    for term in hints:
        if term not in known or term != term.lower() or " " in term:
            full.append(term)  # names, phrases and everything the user added
        elif term not in _RUSSIAN_TOO:
            common.append(term)
    return full, common


class _Whisper:
    title = "Whisper large-v3-turbo"
    repo = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
    revision = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
    files = ["config.json", "preprocessor_config.json", "tokenizer.json", "vocabulary.json", "model.bin"]

    def __init__(self):
        self._model = None

    def load(self, offline: bool, progress: Progress | None = None) -> None:
        folder = _fetch(self.repo, self.revision, self.files, offline, progress)

        from faster_whisper import WhisperModel

        self._model = WhisperModel(str(folder), device="cpu", compute_type="int8", cpu_threads=_threads())
        self._encode = self._model.encode

    def run(self, pcm: np.ndarray, language: str, hints: list[str]) -> str:
        # Language detection and transcription both encode the audio, 6 s each time. A chunk always fits
        # into one Whisper window, so the first result can be used for both.
        encoded = []

        def encode_once(features):
            if not encoded:
                encoded.append(self._encode(features))
            return encoded[0]

        self._model.encode = encode_once
        segments, _ = self._model.transcribe(
            pcm,
            language=language if language in ("ru", "en") else None,
            beam_size=1,
            temperature=[0.0, 0.4],
            without_timestamps=True,
            condition_on_previous_text=False,
            initial_prompt=_prompt(hints),
        )
        return " ".join(
            s.text.strip() for s in segments if not _is_hallucination(s.text, s.no_speech_prob, s.avg_logprob)
        )


def _prompt(hints: list[str]) -> str | None:
    """Whisper reads only the end of a long prompt, so the user's own words go last."""
    known = set(PROMPT_TERMS)
    ordered = [h for h in hints if h in known] + [h for h in hints if h not in known]
    return ", ".join(ordered) + "." if ordered else None


def _multilingual() -> _Gigaam:
    return _Gigaam("GigaAM Multilingual v2", "gigaam-multilingual-v2-e2e-rnnt", "istupakov/gigaam-multilingual-v2-onnx",
                   "39b9977f675ece233cb98c6a6aad03262bc47165", "multilingual_v2_rnnt", True)


def _fast() -> _Gigaam:
    return _Gigaam("GigaAM v4", "gigaam-v4-e2e-rnnt", "istupakov/gigaam-v4-onnx",
                   "8dc5855a691fb7f77081a46bf74c33980647c137", "v4_rnnt", False)


_BACKENDS = {"auto": _multilingual, "fast": _fast, "whisper": _Whisper}


class Engine:
    def __init__(self, engine_id: str = "auto"):
        self.engine_id = engine_id if engine_id in ENGINES else "auto"
        self.name = ""
        self._backend = None

    def load(self, progress: Progress | None = None) -> None:
        """Load and warm up. The first load downloads the model (0.25 to 1.6 GB) and calls progress(done, total) in bytes."""
        try:
            self._start(_BACKENDS[self.engine_id](), offline=False, progress=progress)
            return
        except Exception as error:
            log.exception("could not load engine %s", self.engine_id)
            failure = error
        if self.engine_id == "auto":
            # Better a weaker model that is already on disk than no dictation at all.
            for make in (_fast, _Whisper):
                try:
                    self._start(make(), offline=True)
                    log.warning("using %s instead", self.name)
                    return
                except Exception as error:
                    log.info("fallback not available: %s", error)
        raise RuntimeError(_explain(failure)) from failure

    def _start(self, backend, offline: bool, progress: Progress | None = None) -> None:
        backend.load(offline, progress)
        # The first run is slow and shows whether the model works at all.
        noise = np.random.default_rng(0).normal(0, 0.001, 3 * RATE).astype(np.float32)
        backend.run(noise, "ru", ["Golos"])
        _speech_spans(noise)
        self._backend = backend
        self.name = backend.title

    def transcribe(self, pcm: np.ndarray, language: str = "auto", hints: list[str] = ()) -> str:
        if self._backend is None:
            raise RuntimeError("Модель распознавания ещё не загружена.")
        pcm = np.nan_to_num(np.asarray(pcm, dtype=np.float32).reshape(-1))
        if pcm.size == 0:
            return ""
        pcm = pcm - pcm.mean()
        hints = [h.strip() for h in hints if h.strip()]
        texts = [self._backend.run(pcm[a:b], language, hints).strip() for a, b in _pack(_speech_spans(pcm), pcm.size)]
        return " ".join(t for t in texts if t)


def _explain(error: Exception) -> str:
    from huggingface_hub.errors import HfHubHTTPError, LocalEntryNotFoundError, OfflineModeIsEnabled

    if isinstance(error, OSError) and error.errno == 28:
        return "Не хватает места на диске для модели распознавания. Освободите 2 ГБ и попробуйте ещё раз."
    network = (HfHubHTTPError, LocalEntryNotFoundError, OfflineModeIsEnabled, ConnectionError, TimeoutError)
    if isinstance(error, network) or type(error).__module__.startswith("httpx"):
        return "Не удалось скачать модель распознавания. Проверьте интернет и попробуйте ещё раз."
    if isinstance(error, MemoryError):
        return "Не хватает памяти для модели распознавания. Закройте лишние программы или выберите быстрый движок."
    return f"Не удалось запустить распознавание речи: {error}"
