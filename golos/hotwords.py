"""Term-aware decoding for GigaAM: the user's words compete with a small advantage while the speech is decoded.

Plain decoding writes what it heard ("Zerkal"). Here a small beam search gives a bonus to letters that continue
a known term and takes the bonus back if the term is not completed, so only sounds that fit a term become one.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

import numpy as np

BONUS = 1.4  # log-probability per letter of a term
FULL_LETTERS = 6  # later letters add little: long words need no more help, and would win over silence
FLOOR = -8.0  # a token the sound itself makes this unlikely gets no bonus, so terms cannot appear out of nothing
BEAM = 4
PRUNE = 8.0
_ROOT, _DEAD = 0, -1


def _variants(term: str) -> set[str]:
    """Spellings the model may use for one term: "MegaCook" / "Mega Cook", "Next.js" / "NextJS"."""
    split = re.sub(r"(?<=[a-zа-яё0-9])(?=[A-ZА-ЯЁ])", " ", term)
    return {re.sub(r"\s+", " ", v).strip().lower() for v in (term, split, term.replace(".", ""), term.replace("-", " "))}


class Hotwords:
    """`terms` get the full bonus, `common` (ordinary words such as "deploy") half of it."""

    def __init__(self, terms: Iterable[str], common: Iterable[str], vocab: dict[int, str], bonus: float = BONUS):
        self._tokens = [vocab.get(i, "").lower() for i in range(max(vocab) + 1)]
        self._special = [t.startswith("<") for t in self._tokens]
        self._children: list[dict[str, int]] = [{}]
        self._terminal = [False]
        self._value = [0.0]  # bonus collected on the way to a node
        self._spelling: dict[str, str] = {}
        for term, weight in [(t, bonus) for t in terms] + [(t, bonus / 2) for t in common]:
            for variant in _variants(term):
                node, value, letters = _ROOT, 0.0, 0
                for ch in variant:
                    letters += ch.isalnum()
                    value += weight * ch.isalnum() * (1 if letters <= FULL_LETTERS else 0.25)
                    if ch not in self._children[node]:
                        self._children[node][ch] = len(self._children)
                        self._children.append({})
                        self._terminal.append(False)
                        self._value.append(0.0)
                    node = self._children[node][ch]
                    self._value[node] = max(self._value[node], value)
                if node != _ROOT:
                    self._terminal[node] = True
                    self._spelling.setdefault(variant, term)
        self._cache: dict[tuple, tuple] = {}
        self.start = (_ROOT, 0.0, "")  # trie node, bonus that is not confirmed yet, current word

    def advance(self, state: tuple, token: int) -> tuple[tuple, float]:
        """State after a token, and the change of the score."""
        node, pending, word = state
        gain = 0.0
        for ch in self._tokens[token]:
            child = self._children[node].get(ch) if node != _DEAD else None
            if ch.isalnum():
                word += ch
                if child is not None:
                    step = self._value[child] - self._value[node]
                    node, pending, gain = child, pending + step, gain + step
                else:
                    gain -= pending
                    node, pending = self._walk(word)  # the last word may start another term
                    gain += pending
            else:
                if node > 0 and self._terminal[node]:
                    pending = 0.0  # a whole term: the bonus stays
                if child is None:
                    gain -= pending
                    node, pending = _ROOT, 0.0
                else:
                    node = child
                word = ""
        return (node, pending, word), gain

    def _walk(self, word: str) -> tuple[int, float]:
        node = _ROOT
        for ch in word:
            node = self._children[node].get(ch, _DEAD)
            if node == _DEAD:
                return _DEAD, 0.0
        return node, self._value[node]

    def scores(self, state: tuple) -> np.ndarray:
        """Score change for every possible next token."""
        key = state if state[0] != _DEAD else (_DEAD, state[1], "")
        if key not in self._cache:
            if len(self._cache) > 2000:
                self._cache.clear()
            row = np.zeros(len(self._tokens), np.float32)
            for i, special in enumerate(self._special):
                if not special:
                    row[i] = self.advance(state, i)[1]
            self._cache[key] = row
        return self._cache[key]

    def finish(self, state: tuple) -> float:
        node, pending, _ = state
        return 0.0 if node > 0 and self._terminal[node] else -pending

    def respell(self, text: str) -> str:
        """Write recognised terms the way the user writes them ("Megacook" -> "MegaCook")."""
        for variant, term in self._spelling.items():
            if re.search(r".[A-ZА-ЯЁ.]", term):  # ordinary words keep the case the sentence gave them
                text = re.sub(rf"(?<!\w){re.escape(variant)}(?!\w)", lambda _: term, text, flags=re.IGNORECASE)
        return text


def _log_softmax(x: np.ndarray) -> np.ndarray:
    x = x - x.max(axis=-1, keepdims=True)
    return x - np.log(np.exp(x).sum(axis=-1, keepdims=True))


def decode(encoded: np.ndarray, length: int, decoder, joiner, blank: int, hotwords: Hotwords, *,
           max_symbols: int = 3, hidden: int = 320, beam: int = BEAM) -> list[int]:
    """Beam search over one utterance. `encoded` is (frames, features)."""

    def predict(tokens, h, c):
        return decoder.run(["dec", "h", "c"], {"x": np.array(tokens, np.int64)[:, None], "h.1": h, "c.1": c})

    zeros = np.zeros((1, 1, hidden), np.float32)
    dec, h, c = predict([blank], zeros, zeros)
    # score, tokens, (decoder output, h, c), state of the term matcher
    beams = [(0.0, (), (dec[0], h[:, 0], c[:, 0]), hotwords.start)]
    for t in range(length):
        frame = encoded[t][None, :, None]
        done: dict[tuple, tuple] = {}
        active = beams
        for step in range(max_symbols + 1):
            out = np.stack([b[2][0] for b in active]).transpose(0, 2, 1)
            logits = joiner.run(["joint"], {"enc": np.repeat(frame, len(active), axis=0), "dec": out})[0]
            logp = _log_softmax(logits.reshape(len(active), -1).astype(np.float64))
            for b, row in zip(active, logp):
                score = b[0] + row[blank]
                old = done.get(b[1])
                done[b[1]] = (float(np.logaddexp(old[0], score)) if old else score, *b[1:])
            if step == max_symbols or np.expm1(logp[:, blank]).min() > -np.exp(FLOOR):
                break  # surely nothing starts in this frame: every token is below the floor
            best = max(d[0] for d in done.values())
            options = []
            for i, (b, row) in enumerate(zip(active, logp)):
                change = hotwords.scores(b[3])
                total = b[0] + row + np.where(row > FLOOR, change, np.minimum(change, 0))
                total[blank] = -np.inf
                for token in np.argpartition(total, -beam)[-beam:]:
                    if total[token] > best - PRUNE:
                        options.append((float(total[token]), i, int(token)))
            options = sorted(options, reverse=True)[:beam]
            if not options:
                break
            dec, h, c = predict([o[2] for o in options], np.stack([active[o[1]][2][1] for o in options], 1),
                                np.stack([active[o[1]][2][2] for o in options], 1))
            active = [(score, active[i][1] + (token,), (dec[k], h[:, k], c[:, k]),
                       hotwords.advance(active[i][3], token)[0]) for k, (score, i, token) in enumerate(options)]
        beams = sorted(done.values(), key=lambda b: b[0], reverse=True)[:beam]
        beams = [b for b in beams if b[0] > beams[0][0] - PRUNE]
    return list(max(beams, key=lambda b: b[0] + hotwords.finish(b[3]))[1])
