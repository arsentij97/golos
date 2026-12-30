"""Turns raw recognizer output into the text that gets inserted."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher

from .config import Config
from .terms import KNOWN_FIXES

# Only hesitation sounds. "ну", "типа" and "хм" are often meant, and "мм" is also millimetres.
_FILLER = r"(?:э+м*|э+(?:-э+)+|м{3,}|u+h+m*|u+m+|e+rm+)"
_FILLERS = re.compile(rf"(?<![\w-]){_FILLER}(?![\w-])(?:\s*(?:,|\.{{2,}}|…))?", re.IGNORECASE)

# Russian commands are unusual enough in prose to match anywhere. "new line" is not
# ("a new line of products"), so the English ones must stand apart from the sentence.
_PARAGRAPH = re.compile(
    r"[\s,;:—–-]*(?:\bновый абзац\b|(?:(?<=[.,!?;:])\s*|^)new paragraph\b(?=\s*(?:[.,!?;:]|$)))[\s.,!?;:]*",
    re.IGNORECASE,
)
_NEWLINE = re.compile(
    r"[\s,;:—–-]*(?:\bновая строка\b|(?:(?<=[.,!?;:])\s*|^)new line\b(?=\s*(?:[.,!?;:]|$)))[\s.,!?;:]*",
    re.IGNORECASE,
)
_ENTER = re.compile(r"[\s,;:—–-]*\b(?:нажми(?:те)? (?:энтер|интер|enter)|press enter)\b[\s.,!?;:]*$", re.IGNORECASE)


@dataclass(frozen=True)
class Processed:
    text: str
    press_enter: bool = False


def _capitalize_starts(text: str) -> str:
    return re.sub(r"(^|\n)([^\W\d_])", lambda m: m[1] + m[2].upper(), text)


def _drop_fillers(text: str) -> str:
    cleaned = _FILLERS.sub("", text)
    if cleaned == text:
        return text
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([,.!?;:…])", r"\1", cleaned)  # "слово , ещё" -> "слово, ещё"
    cleaned = re.sub(r",(?:\s*,)+", ",", cleaned)
    cleaned = re.sub(r",\s*([.!?])", r"\1", cleaned)
    cleaned = re.sub(r"([.!?…])\s*[,.](?=\s|$)", r"\1", cleaned)
    cleaned = re.sub(r"^[\s,.;:…]+", "", cleaned)
    # A sentence that lost its first word needs a new capital letter.
    cleaned = re.sub(r"([.!?]\s+)([^\W\d_])", lambda m: m[1] + m[2].upper(), cleaned)
    return _capitalize_starts(cleaned.strip())


_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "j", "з": "z", "и": "i", "й": "i",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "iu", "я": "ia",
})


def _sound(word: str) -> str:
    """A rough spelling-independent form: "Vercel", "Versel" and "версел" all give "versel"."""
    s = word.lower().translate(_TRANSLIT)
    s = re.sub(r"c(?=[eiy])", "s", s)
    s = re.sub(r"c(?!h)|q", "k", s)
    s = s.replace("ph", "f").replace("w", "v").replace("y", "i").replace("x", "ks")
    return re.sub(r"(.)\1+", r"\1", s)


def _apply_dictionary(text: str, dictionary: list[str]) -> str:
    """The fast recognizers cannot be told about special words, so near misses are corrected here."""
    words = [" ".join(w.split()) for w in dictionary if w.strip()]
    exact = {w.lower(): w for w in words}
    for phrase in (w for w in words if not re.fullmatch(r"\w+", w)):
        text = re.sub(rf"(?<!\w){re.escape(phrase)}(?!\w)", lambda m, p=phrase: p, text, flags=re.IGNORECASE)
    # Only Latin words are matched by sound: Russian ones would lose their case endings.
    latin = [(w, _sound(w)) for w in words if re.fullmatch(r"[A-Za-z]{4,}", w)]

    def fix(m: re.Match) -> str:
        token = m[0]
        low = token.lower()
        if low in exact:
            return exact[low]
        best, best_score = token, 0.0
        sound = _sound(token)
        for word, target in latin:
            if low.startswith(word.lower()):  # "commits" is not a misheard "commit"
                return token
            if sound == target:
                score = 1.0
            elif min(len(sound), len(target)) >= 5 and sound[0] == target[0]:
                score = SequenceMatcher(None, sound, target).ratio()
            else:
                continue
            # One wrong letter in a short word often makes a different real word.
            needed = 0.8 if min(len(sound), len(target)) >= 6 else 0.85
            if score >= needed and score > best_score:
                best, best_score = word, score
        return best

    return re.sub(r"[^\W\d_]+", fix, text) if exact else text


def _apply_replacements(text: str, replacements: dict[str, str], whole_phrase: bool = True) -> str:
    table = {" ".join(k.lower().split()): v for k, v in replacements.items() if k.strip()}
    if not table:
        return text
    whole = " ".join(text.lower().strip(" \t\n.,!?;:…").split())
    if whole_phrase and whole in table:  # the snippet is the whole phrase: do not keep the recognizer's full stop
        return table[whole]
    keys = sorted(table, key=len, reverse=True)
    pattern = "|".join(r"\s+".join(map(re.escape, k.split())) for k in keys)
    return re.sub(
        rf"(?<!\w)(?:{pattern})(?!\w)",
        lambda m: table[" ".join(m[0].lower().split())],
        text,
        flags=re.IGNORECASE,
    )


def _fix_terms(text: str, cfg: Config) -> str:
    fixes = {wrong: right for wrong, right in KNOWN_FIXES.items() if wrong.lower() not in {w.lower() for w in cfg.dictionary}}
    text = _apply_replacements(text, fixes, whole_phrase=False)
    return _apply_dictionary(text, cfg.dictionary)


def process(raw: str, cfg: Config, polish: Callable[[str], str] = lambda text: text) -> Processed:
    """polish gets plain prose only: spoken commands are taken out before it, replacements are inserted after it."""
    text = raw.strip()
    enter = False
    if cfg.remove_fillers:
        text = _drop_fillers(text)
    if cfg.voice_commands:
        stripped = _ENTER.sub("", text)
        enter = stripped != text
        text = _PARAGRAPH.sub("\n\n", stripped)
        text = _NEWLINE.sub("\n", text)
    text = _fix_terms(text, cfg)
    if re.search(r"\w", text):
        text = "".join(part if not part.strip() else polish(part) for part in re.split(r"(\n+)", text))
    if "\n" in text:
        text = _capitalize_starts(text)
    text = _apply_replacements(text, cfg.replacements)
    if not re.search(r"\w", text) and "\n" not in text:
        text = ""  # nothing but stray punctuation
    if text and not enter and text[-1] in ".!?…":
        text += " "  # so the next dictation does not stick to this one
    return Processed(text, enter)
