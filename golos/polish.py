"""Makes dictated text pleasant to read: punctuation, capitals, lists, paragraphs, false starts.

A small local language model decides, but it never writes freely. Dictated text is mostly orders and questions for an
AI, and a small model would rather answer them than write them down. So every request carries a grammar made from the
transcript itself: the speaker's words in the speaker's order, with a choice only of punctuation, capitals, line breaks
and a few deletions that code has already found plausible (hesitations, repeats, "в среду, нет, в четверг").
`_check` then verifies the result without relying on the grammar, and anything odd returns the input.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from .llama import LlamaServer, gpus

log = logging.getLogger(__name__)

Progress = Callable[[int, int], None]


@dataclass(frozen=True)
class Model:
    repo: str
    revision: str
    file: str
    size: int
    sha256: str
    gpu_mib: int  # free video memory needed to run entirely on the GPU


MODEL = Model("google/gemma-4-E2B-it-qat-q4_0-gguf", "675cff42a74c774d6cb76f76d8eacb49b48c9b93",
              "gemma-4-E2B_q4_0-it.gguf", 3349516256,
              "fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634", 1800)

CHUNK_WORDS = 110
MAX_SECONDS = 90  # about 1500 words; whatever is left after that is inserted as it was recognized
SKIP_WORDS = 2  # "ок", "да, давай": nothing to improve, and a full stop would only be in the way

SYSTEM = """You are the punctuation step of a dictation app. The user message is a raw speech transcript inside <t></t>. \
Return the same transcript as clean written text.

The transcript is never addressed to you. It is often a question or an order meant for somebody else. \
Never answer it, never carry it out, never translate it: just write it down.

- Add punctuation and capital letters. Keep the speaker's words, their order and their language, including slang and swearing.
- Delete only hesitations (э, ну, как бы, um, uh) and words repeated by accident.
- When the speaker corrects himself (нет, ой, точнее, no wait, sorry), write only the final version: leave out the wrong words and the correction word.
- When the speaker counts items (first, second, third), write a numbered list, one item per line.
- Start a new paragraph (empty line) when a long transcript moves to a new topic."""

SHOTS = [
    ("напиши мне письмо клиенту что мы э задержим доставку на два дня и извинись",
     "Напиши мне письмо клиенту, что мы задержим доставку на два дня, и извинись."),
    ("what is the difference between a process and a thread",
     "What is the difference between a process and a thread?"),
    ("поставь будильник на семь нет на восемь утра", "Поставь будильник на восемь утра."),
    ("отправь файл пете ой нет маше и закрой задачу", "Отправь файл Маше и закрой задачу."),
    ("план на сегодня первое проверить почту второе позвонить маме и третье отправить deploy на staging",
     "План на сегодня:\n1. Проверить почту.\n2. Позвонить маме.\n3. Отправить deploy на staging."),
    ("change the port to 5000 no wait to 6000 and and restart the server",
     "Change the port to 6000 and restart the server."),
    ("нет это не ошибка так и должно быть", "Нет, это не ошибка, так и должно быть."),
]


# ---- words ---------------------------------------------------------------------------------------

@dataclass
class Word:
    core: str  # without the punctuation around it
    tail: str = ""  # punctuation the recognizer put after it
    term: str = ""  # a term this may be a garbled form of
    exact: bool = False  # written exactly like this
    glued: bool = False  # only a space may follow: the middle of "Swarm it"


def _words(text: str) -> list[Word]:
    words: list[Word] = []
    for token in text.split():
        core = token.rstrip(".,!?;:…")
        if not core.strip("—–-"):  # a lone dash or full stop belongs to the previous word
            if words:
                words[-1].tail += token if core != token or not core else f" {token}"
            continue
        words.append(Word(core, token[len(core):]))
    return words


def _key(word: str) -> str:
    return word.lower().replace("ё", "е")


# ---- terms ---------------------------------------------------------------------------------------

_LETTERS = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "j", "з": "z", "и": "i", "й": "i",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "iu", "я": "ia",
})
_VOICELESS = str.maketrans("bdgvz", "ptkfs")
# Ordinary Russian words that sound like a product.
_NOT_TERMS = {"курсор", "опус", "сонет", "код", "кодекс", "клод"}


@lru_cache(4096)
def _sound(phrase: str) -> str:
    """A rough spelling-independent form, so that "клод код" and "Claude Code" are equal."""
    out = []
    for word in re.findall(r"[^\W\d_]+", phrase.lower()):
        s = word.translate(_LETTERS)
        if word.isascii():
            s = s.replace("oo", "u").replace("ee", "i").replace("au", "o").replace("ph", "f")
            s = re.sub(r"(?<=[^aeiou])e$", "", s) if len(s) > 3 else s
            s = re.sub(r"c(?=[eiy])", "s", s)
            s = re.sub(r"c(?!h)|q", "k", s)
        out.append(s.replace("w", "v").replace("y", "i").replace("x", "ks"))
    sound = re.sub(r"(.)\1+", r"\1", "".join(out))
    return sound[:-1] + sound[-1].translate(_VOICELESS) if sound else ""  # "Zergid" is "Zerg it"


def _match(source: str, size: int, term: str) -> float:
    """How surely `source` is a garbled `term`: 1 and more is certain, 0 is no."""
    if source.lower() == term.lower():
        return 2.0
    heard, meant = _sound(source), _sound(term)
    if min(len(heard), len(meant)) < 5 or abs(len(heard) - len(meant)) > 2 or heard[0] != meant[0]:
        return 0.0
    if size > max(len(term.split()), 2):
        return 0.0
    if source.isascii():  # English words may be exactly what was said: "not on" is not Notion, "doctor" is not Docker
        if size > 1 and source.split()[-1].lower() == "id":
            return 0.0
        if size == len(term.split()) == 2 and term.split()[-1].lower() == source.split()[-1].lower():  # "cloud code"
            return 1.0 if _likeness(source.split()[0], term.split()[0]) >= 0.85 else 0.0
        return 1.0 if heard == meant else 0.0
    score = SequenceMatcher(None, heard, meant).ratio()
    needed = 0.81 if size == 1 or size == len(term.split()) else 1.0  # "коек из" is not Codex
    return score if score >= needed and heard[-1] == meant[-1] else 0.0  # "докере": keep the ending


def _likeness(a: str, b: str) -> float:
    return SequenceMatcher(None, _sound(a), _sound(b)).ratio()


def _restore_terms(words: list[Word], terms: list[str]) -> list[Word]:
    """Replace what is clearly a garbled name; where a real Russian word is possible, only offer the name."""
    names = [t for t in dict.fromkeys(" ".join(t.split()) for t in terms) if t != t.lower()]
    result, i = [], 0
    while i < len(words):
        best, best_size, best_score = "", 1, 0.0
        for size in (3, 2, 1):
            window = words[i:i + size]
            if len(window) < size or any(w.tail for w in window[:-1]) or any(re.search(r"[\d_/@]", w.core) for w in window):
                continue
            source = " ".join(w.core for w in window)
            for term in names:
                if (score := _match(source, size, term)) > best_score:
                    best, best_size, best_score = term, size, score
        last = words[i + best_size - 1]
        if not best:
            result.append(last)
        elif best_size == len(best.split()) == 1 and (not last.core.isascii() or best[1:] == best[1:].lower()):
            # "докер", "strip", "notion" may be meant literally, "github" and "megacook" may not
            result.append(Word(last.core, last.tail, "" if _key(last.core) in _NOT_TERMS else best))
        else:
            pieces = best.split()
            result += [Word(piece, exact=True, glued=True) for piece in pieces[:-1]] + [Word(pieces[-1], last.tail, exact=True)]
        i += best_size
    return result


# ---- deletions -----------------------------------------------------------------------------------

_HESITATION = re.compile(r"(?:э+м*|э+(?:-э+)+|м{2,}|a?h+m+|u+h+m*|u+m+|e+rm+)", re.IGNORECASE)
_FILLERS = [("ну",), ("вот",), ("как", "бы"), ("так", "сказать")]
_OPENERS = [("короче",), ("значит",), ("типа",)]  # fillers only at the start: "сделай короче" is an order
_CORRECTIONS = sorted((tuple(m.split()) for m in (
    "нет", "ой", "ой нет", "нет нет", "нет стоп", "стоп", "стоп нет", "точнее", "вернее", "то есть", "нет подожди", "нет погоди",
    "ой извини", "хотя нет", "no", "no no", "no wait", "wait no", "wait", "no sorry", "sorry", "i mean", "no i mean",
    "actually", "or rather", "scratch that", "no actually")), key=len, reverse=True)
_NOT_CORRECTION_AFTER = {"или", "если", "что", "почему", "or", "if", "say", "says", "with", "there", "has", "have", "is"}
_KEEP_DOUBLE = {"очень", "да", "нет", "много", "чуть", "еле", "very", "so", "really", "that", "had", "bye", "far", "way"}
_NUMBERS = set("""ноль один одну два две три четыре пять шесть семь восемь девять десять одиннадцать двенадцать пятнадцать
двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто сто двести триста пятьсот тысяча
one two three four five six seven eight nine ten eleven twelve fifteen twenty thirty forty fifty sixty seventy eighty
ninety hundred thousand""".split())
_DAYS = set("""понедельник вторник среда среду четверг пятница пятницу суббота субботу воскресенье сегодня завтра послезавтра
monday tuesday wednesday thursday friday saturday sunday today tomorrow""".split())


def _is_number(word: str) -> bool:
    return word in _NUMBERS or bool(re.fullmatch(r"\d+(?:[.,:]\d+)*", word))


def _parallel(old: str, new: str) -> bool:
    """Whether `new` can take the place of `old`: the sign of a correction rather than of a plain "нет"."""
    if old == new or (_is_number(old) and _is_number(new)) or (old in _DAYS and new in _DAYS):
        return True
    return len(old) >= 4 and len(new) >= 4 and not old.isascii() and not new.isascii() and old[-2:] == new[-2:]


def _deletions(words: list[Word]) -> dict[int, set[int]]:
    """start -> ends of the spans the model is allowed to leave out."""
    keys = [_key(w.core) for w in words]
    n = len(keys)
    found: dict[int, set[int]] = {}

    def allow(start: int, end: int) -> None:
        if end < n or start > 0:
            found.setdefault(start, set()).add(end)

    for i in range(n):
        if _HESITATION.fullmatch(keys[i]):
            allow(i, i + 1)
        for filler in _FILLERS:
            if tuple(keys[i:i + len(filler)]) == filler:
                allow(i, i + len(filler))
        starts = i == 0 or words[i - 1].tail[-1:] in tuple(".!?…") or i in {e for ends in found.values() for e in ends}
        if starts and (keys[i],) in _OPENERS and i + 1 < n:
            allow(i, i + 1)
        for size in range(1, 7):
            if keys[i:i + size] == keys[i + size:i + 2 * size] and len(keys[i:i + size]) == size:
                if size > 1 or not (keys[i] in _KEEP_DOUBLE or _is_number(keys[i])):
                    allow(i, i + size)
        marker = next((m for m in _CORRECTIONS if tuple(keys[i:i + len(m)]) == m), None)
        end = i + len(marker) if marker else 0
        if marker and 0 < i and end < n and keys[i - 1] not in _NOT_CORRECTION_AFTER:
            for start in range(max(0, i - 4), i):
                # The repair may open with one extra word: "синим, точнее тёмно синим".
                if _parallel(keys[start], keys[end]) or (start == i - 1 and end + 1 < n and _parallel(keys[start], keys[end + 1])):
                    allow(start, end)
    return found


_SURE = {("нет",), ("ой",), ("точнее",), ("вернее",), ("i", "mean")}
_SUREST = {("ой", "нет"), ("ой", "извини"), ("no", "wait"), ("wait", "no"), ("no", "sorry"), ("no", "i", "mean")}  # never plain words
_PREPOSITIONS = {"в": "в", "во": "в", "к": "к", "ко": "к", "с": "с", "со": "с", "на": "на", "для": "для", "до": "до", "от": "от",
                 "to": "to", "at": "at", "on": "on", "in": "in", "for": "for", "from": "from", "by": "by"}


def _drop_corrected(words: list[Word]) -> list[Word]:
    """The model often keeps "в среду, нет, в четверг" as it is. When one day, number or addressee plainly replaces
    another, code decides instead."""
    keys = [_key(w.core) for w in words]
    for i in range(1, len(keys)):
        marker = next((m for m in _CORRECTIONS if tuple(keys[i:i + len(m)]) == m), None)
        if marker not in _SURE and marker not in _SUREST:
            continue
        for size in (2, 1):  # "в среду нет в четверг", "16 нет 18"
            old, new = keys[max(0, i - size):i], keys[i + len(marker):i + len(marker) + size]
            if len(old) < size or len(new) < size:
                continue
            same_place = size == 2 and old[0] in _PREPOSITIONS and _PREPOSITIONS[old[0]] == _PREPOSITIONS.get(new[0])
            if size == 2 and not same_place:
                continue
            same_kind = old[-1] in _DAYS and new[-1] in _DAYS or _is_number(old[-1]) and _is_number(new[-1])
            around = {*keys[i + len(marker) + size:i + len(marker) + size + 2], *keys[max(0, i - size - 2):i - size]}
            if (same_kind or same_place and marker in _SUREST) and not {"да", "yes", "есть", "можно"} & around:
                return words[:i - size] + _drop_corrected(words[i + len(marker):])
    return words


# ---- lists ---------------------------------------------------------------------------------------

_ORDINALS = {}
for _n, _forms in enumerate((
        "первое первая первый first один one", "второе вторая второй second два two", "третье третья третий third три three",
        "четвертое четвертая четвертый fourth четыре four", "пятое пятая пятый fifth пять five", "шестое шестая шестой sixth шесть six",
        "седьмое седьмая седьмой seventh семь seven", "восьмое восьмая восьмой eighth восемь eight"), 1):
    for _form in _forms.split():
        _ORDINALS[_form] = _n
_COUNTING = {"один", "one", "два", "two", "три", "three", "четыре", "four", "пять", "five", "шесть", "six", "семь", "seven", "восемь", "eight"}
_LIST_LABELS = {"пункт", "номер", "number", "point", "item"}


def _ordinals(words: list[Word]) -> dict[int, tuple[int, int]]:
    """start -> (end, number) of spoken item numbers. Only a real sequence counts: 1, 2 and maybe more, in order."""
    keys = [_key(w.core) for w in words]
    spoken = []
    for i, key in enumerate(keys):
        number = _ORDINALS.get(key)
        if not number or i + 1 >= len(keys):
            continue
        start = i
        if key in _COUNTING:
            if i == 0 or keys[i - 1] not in _LIST_LABELS:
                continue
            start = i - 1
        if start > 0 and keys[start - 1] in ("и", "and"):
            start -= 1
        spoken.append((start, i + 1, number))
    for first in (k for k, item in enumerate(spoken) if item[2] == 1):
        run = [spoken[first]]
        for item in spoken[first + 1:]:
            if item[2] == run[-1][2] + 1:
                run.append(item)
        if len(run) >= 2:
            return {start: (end, number) for start, end, number in run}
    return {}


# ---- grammar -------------------------------------------------------------------------------------

def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _spelling(word: Word) -> str:
    """How the word may be written: letters are fixed, capitals are free unless the word is an identifier."""
    core = word.core
    if word.exact:
        rule = _quote(core)
    elif re.fullmatch(r"[a-z]+(?:'[a-z]+)?", core):
        rule = " ".join(f"[{c}{c.upper()}]" if c.isalpha() else _quote(c) for c in core)
    elif re.fullmatch(r"[^\W\d_][^\W\d_A-ZА-ЯЁ]*(?:-[^\W\d_]+)*", core) and core[0].lower() != core[0].upper():
        rule = f"[{core[0].lower()}{core[0].upper()}] {_quote(core[1:])}" if len(core) > 1 else f"[{core.lower()}{core.upper()}]"
    else:
        rule = _quote(core)
    return f"({rule} | {_quote(word.term)})" if word.term else rule


def _grammar(words: list[Word]) -> str:
    n = len(words)
    skips, items = _deletions(words), _ordinals(words)
    lines = [
        "root ::= " + ("w0" if 0 not in items else f'w0 | "1. " w{items[0][0]}'),
        'sep ::= [»"]? ([,.?!:;]? " " | " — " | [.?!:] "\\n\\n" | [,.?!:;]? "\\n" "\\n"? ([1-9] ". " | "- "))',
        'item ::= [»"]? [,.?!:;]? "\\n" "\\n"?',
        'end ::= [»"]? [.?!]?',
    ]
    for i, word in enumerate(words):
        after = []
        if i + 1 == n:
            after.append("end")
        elif word.glued:
            after.append(f'" " w{i + 1}')
        else:
            after.append(f"sep w{i + 1}")
            if not word.core.isascii() and not words[i + 1].core.isascii():
                after.append(f'"-" w{i + 1}')  # "какой то", "тёмно синий"
            if i + 1 in items:
                end, number = items[i + 1]
                after.append(f'item "{number}. " w{end}')
        options = [f'[«"]? {_spelling(word)} ({" | ".join(after)})']
        options += [f"w{end}" for end in sorted(skips.get(i, ())) if end < n]
        lines.append(f"w{i} ::= " + " | ".join(options))
    return "\n".join(lines)


# ---- check ---------------------------------------------------------------------------------------

_BREAK = re.compile(r"\n+(?:\d\. |- )?")


def _check(words: list[Word], output: str) -> list[int] | None:
    """Independent of the grammar: every word of `output` must be the next word of the input, and everything left
    out must be a deletion that `_deletions` or `_ordinals` allows. Returns the input position of each output word."""
    items, skips = _ordinals(words), _deletions(words)
    numbers = {number for _, number in items.values()}
    written = []  # (word, number of the list item it opens)
    for part in re.split(r"(\n+(?:\d\. |- )?|\s+)", "\n" + output if re.match(r"\d\. ", output) else output):
        if marker := re.search(r"(\d)\. $", part):
            written.append((None, int(marker[1])))
        elif part.strip(' \n—-«»"'):
            written.append((part, 0))
    positions: list[int] = []
    # All input positions that can explain the output so far, each with the positions of the words behind it.
    states: dict[int, list[int]] = {0: positions}

    def widen(states: dict[int, list[int]]) -> dict[int, list[int]]:
        queue = list(states)
        while queue:
            at = queue.pop()
            for end in skips.get(at, ()):
                if end not in states:
                    states[end] = states[at]
                    queue.append(end)
        return states

    for word, number in written:
        states = widen(states)
        following: dict[int, list[int]] = {}
        for at, behind in states.items():
            if word is None:
                following[at] = behind
                if at in items and items[at][1] == number and number in numbers:
                    following[items[at][0]] = behind
                continue
            glued = ""
            for end in range(at, min(at + 3, len(words))):  # hyphens may have joined up to three words
                glued += ("-" if glued else "") + words[end].core
                shapes = {_key(glued), _key(glued).strip('"«»')} | ({_key(words[at].term)} if end == at and words[at].term else set())
                if {_key(word), _key(word.strip('«»".,!?;:'))} & shapes:
                    following[end + 1] = behind + list(range(at, end + 1))
        if not following:
            return None
        states = following
    states = widen(states)
    return states.get(len(words))


# ---- layout --------------------------------------------------------------------------------------

_TOPIC = re.compile(
    r"(?:(?:и|а|но|так|ну|and|so|ok|okay)[, ]+)?(?:теперь|дальше|далее|во-вторых|в-третьих|следующ\w+|последнее|кстати|"
    r"ещё (?:по|про|один|одно|хочу|надо|нужно)|по поводу|что касается|когда всё|"
    r"now|next|another thing|also|finally|by the way|as for|regarding|one more|the last)\b", re.IGNORECASE)


def _paragraphs(text: str) -> str:
    """Models this small rarely break up long text, so a wall of text is split at sentences that open a new topic."""
    result = []
    for block in text.split("\n\n"):
        sentences = re.split(r"(?<=[.!?])\s(?=[«\"]?[A-ZА-ЯЁ])", block)
        if "\n" in block or len(block.split()) < 45:
            result.append(block)
            continue
        left = len(block.split())
        current: list[str] = []
        for sentence in sentences:
            size = sum(len(s.split()) for s in current)
            if current and left >= 8 and (size >= 15 and _TOPIC.match(sentence) or size >= 70):
                result.append(" ".join(current))
                current = []
            current.append(sentence)
            left -= len(sentence.split())
        result.append(" ".join(current))
    return "\n\n".join(result)


def _tidy(text: str) -> str:
    # A single item is not a list: put it back into its sentence.
    lines = text.split("\n")
    marked = [bool(re.match(r"\d\. |- ", line)) for line in lines]
    for i in range(len(lines) - 1, -1, -1):
        near = [marked[j] for j in (i - 2, i - 1, i + 1, i + 2) if 0 <= j < len(lines)]
        if marked[i] and not any(near):
            lines[i] = re.sub(r"^(?:\d\. |- )", "", lines[i])
            while i > 0 and not lines[i - 1]:
                i -= 1
                del lines[i]
            if i > 0:
                lines[i - 1:i + 1] = [f"{lines[i - 1]} {lines[i]}"]
    text = "\n".join(lines)
    text = re.sub(r"((?:[.!?]\s+|\n+(?:\d\. |- )?|^(?:\d\. )?)[«\"]?)([^\W\d_])(?![\w]*[/_.@]\w)",
                  lambda m: m[1] + m[2].upper(), text)
    if text.count("«") != text.count("»"):
        text = re.sub("[«»]", "", text)
    if text.count('"') % 2:
        text = text.replace('"', "")
    # Items the model numbered itself: 1, 2, 3, whatever it wrote.
    lines, number = text.split("\n"), 0
    for i, line in enumerate(lines):
        if re.match(r"\d\. ", line):
            number += 1
            lines[i] = f"{number}. {line[3:]}"
        elif line:
            number = 0
    return "\n".join(lines)


# ---- public --------------------------------------------------------------------------------------

@dataclass
class Polisher:
    model: Model = MODEL
    device: str = "auto"  # "auto", "gpu", "cpu"
    server: object | None = field(default=None, repr=False)

    def load(self, progress: Progress | None = None) -> None:
        """Blocking: downloads the model once, starts it and warms it up."""
        self.close()
        on_gpu = self.device != "cpu"
        if self.device == "auto" and not any(free >= self.model.gpu_mib for _, _, free in gpus()):
            # On a processor alone every phrase would wait 3-5 seconds longer. The rules below still apply.
            raise RuntimeError("Не хватает видеопамяти для расстановки знаков и списков. Текст вставляется без обработки.")
        path = _download(self.model, progress)
        server = LlamaServer(path, args=["-c", "4096", "-ngl", "99" if on_gpu else "0", *([] if on_gpu else ["--device", "none"])])
        server.start()
        self.server = server
        try:
            self._ask(_words("проверь что всё работает и напиши мне"), 120)  # keeps the fixed prompt in the cache
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        server, self.server = self.server, None
        if server is not None:
            server.stop()

    def polish(self, text: str, terms: list[str] = ()) -> str:
        """Never raises: any problem returns the text it was given."""
        try:
            count = len(text.split())
            deadline = time.monotonic() + min(2.5 + count * 0.1, MAX_SECONDS)
            lines = re.split(r"(\s*\n\s*)", text.strip())
            for i in range(0, len(lines), 2):
                # Lines that are already laid out (a list, a heading) stay as they are.
                if (len(lines) == 1 or len(lines[i].split()) >= 8) and not re.match(r"(?:\d+[.)]|[-*•])\s", lines[i]):
                    lines[i] = self._polish_line(lines[i], list(terms), deadline)
            result = "".join(lines)
            return text[:len(text) - len(text.lstrip())] + result + text[len(text.rstrip()):]
        except Exception as error:
            log.warning("polishing failed: %s", type(error).__name__)  # the message could quote the dictation
            return text

    def _polish_line(self, text: str, terms: list[str], deadline: float) -> str:
        words = _restore_terms(_words(text), terms)
        if not words:
            return text
        plain = _join(words) if [w.core for w in words] != [w.core for w in _words(text)] else text
        if self.server is None or len(words) <= SKIP_WORDS or _is_clean(words):
            return plain
        words = _drop_corrected(words)
        done: list[str] = []
        while words:
            chunk = words[:_cut(words)]
            output = None
            if time.monotonic() < deadline:
                try:
                    output = self._ask(chunk, max(0.5, deadline - time.monotonic()))
                except (OSError, KeyError, IndexError, ValueError) as error:
                    log.warning("polishing failed: %s", type(error).__name__)
                    deadline = 0.0  # do not wait again for every remaining part
            used = _check(chunk, output) if output else None
            if used is None:
                if output:
                    log.warning("polished text rejected (%d words)", len(chunk))
                done.append(_join(chunk))
                words = words[len(chunk):]
                continue
            if len(chunk) < len(words) and not chunk[-1].tail.endswith((".", "!", "?")):
                output, taken = _whole_sentences(output, chunk)  # the cut was arbitrary: the last sentence is unfinished
                chunk = chunk[:taken]
            done.append(_tidy(output))
            words = words[len(chunk):]
        return _paragraphs(" ".join(done))

    def _ask(self, words: list[Word], timeout: float) -> str:
        raw = _join(words)
        messages = [{"role": "system", "content": SYSTEM}]
        for spoken, written in [*SHOTS, (raw, None)]:
            messages.append({"role": "user", "content": f"<t>{spoken}</t>"})
            if written is not None:
                messages.append({"role": "assistant", "content": written})
        answer = self.server.post("/v1/chat/completions", {
            "messages": messages, "temperature": 0, "max_tokens": len(raw) + 60, "cache_prompt": True,
            "grammar": _grammar(words), "chat_template_kwargs": {"enable_thinking": False},
        }, timeout)
        choice = answer["choices"][0]
        return choice["message"]["content"].strip() if choice.get("finish_reason") == "stop" else ""


def _join(words: list[Word]) -> str:
    return " ".join(w.core + w.tail for w in words)


def _is_clean(words: list[Word]) -> bool:
    """A short finished sentence with nothing to delete is not worth the wait."""
    return (len(words) <= 6 and words[0].core[0].isupper() and words[-1].tail[-1:] in tuple(".!?")
            and not _deletions(words) and not any(w.term for w in words))


def _cut(words: list[Word]) -> int:
    """How many words to send now: up to the last full stop that fits."""
    if len(words) <= CHUNK_WORDS + 20:
        return len(words)
    ends = [i + 1 for i in range(CHUNK_WORDS // 3, CHUNK_WORDS) if words[i].tail[-1:] in tuple(".!?")]
    return ends[-1] if ends else CHUNK_WORDS


def _whole_sentences(output: str, chunk: list[Word]) -> tuple[str, int]:
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)", output)]
    for end in reversed(ends):
        for taken in range(len(chunk) - 1, 0, -1):
            # The head of the output must be explained by exactly the first `taken` words.
            if end >= len(output) // 3 and _check(chunk[:taken], output[:end]) is not None:
                return output[:end], taken
    return output, len(chunk)


def _download(model: Model, progress: Progress | None) -> Path:
    """The model file in the Hugging Face cache. A new download is verified; later starts use no network."""
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import LocalEntryNotFoundError
    from tqdm.auto import tqdm

    try:
        return Path(hf_hub_download(model.repo, model.file, revision=model.revision, local_files_only=True))
    except LocalEntryNotFoundError:
        pass

    furthest = 0

    class Bar(tqdm):
        """Reports to the app instead of a console (there may be none)."""

        def __init__(self, *args, **kwargs):
            kwargs.pop("name", None)
            kwargs["disable"] = False
            kwargs["file"] = io.StringIO()
            super().__init__(*args, **kwargs)

        def update(self, n=1):
            result = super().update(n)
            nonlocal furthest  # the library may run two bars for one file
            if progress and self.n > furthest:
                furthest = min(int(self.n), model.size)
                progress(furthest, model.size)
            return result

    log.info("downloading %s", model.repo)
    path = Path(hf_hub_download(model.repo, model.file, revision=model.revision, token=False, tqdm_class=Bar))
    with path.open("rb") as file:
        intact = hashlib.file_digest(file, "sha256").hexdigest() == model.sha256
    if not intact:
        path.resolve().unlink()
        raise RuntimeError("Загруженная модель повреждена. Попробуйте ещё раз.")
    return path
