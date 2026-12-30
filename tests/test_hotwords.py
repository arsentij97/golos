import numpy as np
import pytest

from golos.engine import _split_terms
from golos.hotwords import FLOOR, Hotwords, decode

PIECES = [" Mega", "Co", "ok", "Cook", " Zer", "kal", "g", " it", " Ver", "cel", "sel", " мама", ".", " Claude", " Code",
          " кот", "<blk>"]
VOCAB = dict(enumerate(PIECES))
BLANK = len(PIECES) - 1


def ids(*pieces):
    return [PIECES.index(p) for p in pieces]


def total(words, tokens):
    state, score = words.start, 0.0
    for token in tokens:
        state, change = words.advance(state, token)
        score += change
    return score + words.finish(state)


class Decoder:
    """Its output is just the number of the last token."""

    def run(self, names, inputs):
        n = len(inputs["x"])
        return np.repeat(inputs["x"][:, :, None], 320, axis=2).astype(np.float32), np.zeros((1, n, 320), np.float32), np.zeros((1, n, 320), np.float32)


class Joiner:
    """The "acoustic features" of a frame are simply its log-probabilities, until one of its tokens is written."""

    def run(self, names, inputs):
        logits = inputs["enc"][:, :, 0].copy()
        for row, last in zip(logits, inputs["dec"][:, 0, 0].astype(int)):
            if last != BLANK and row[last] > np.log(1e-6):
                row[:] = np.log(1e-7)
                row[BLANK] = 0
        return [logits[:, None, None, :]]


def frames(*choices):
    """Every choice is {piece: probability}; the rest goes to blank. One blank frame follows each."""
    rows = []
    for choice in choices:
        for probabilities in (choice, {}):
            row = np.full(len(PIECES), 1e-7)
            for piece, p in probabilities.items():
                row[PIECES.index(piece)] = p
            row[BLANK] = 1 - row[:BLANK].sum()
            rows.append(np.log(row))
    return np.array(rows, np.float32)


def recognise(encoded, *terms):
    words = Hotwords(terms, [], VOCAB)
    out = decode(encoded, len(encoded), Decoder(), Joiner(), BLANK, words, max_symbols=1)
    return words.respell("".join(PIECES[i] for i in out).strip())


def test_bonus_only_for_a_complete_term():
    words = Hotwords(["Vercel"], [], VOCAB)
    assert total(words, ids(" Ver", "cel")) > 5
    assert total(words, ids(" Ver", "cel", ".")) > 5
    assert total(words, ids(" Ver")) == pytest.approx(0)
    assert total(words, ids(" Ver", "sel")) == pytest.approx(0)
    assert total(words, ids(" мама")) == 0


def test_phrase_and_its_beginning_are_separate_terms():
    words = Hotwords(["Claude", "Claude Code"], [], VOCAB)
    alone = total(words, ids(" Claude"))
    assert total(words, ids(" Claude", " кот")) == pytest.approx(alone)
    assert total(words, ids(" Claude", " Code")) > alone


def test_common_words_get_half():
    assert total(Hotwords([], ["Vercel"], VOCAB), ids(" Ver", "cel")) == pytest.approx(
        total(Hotwords(["Vercel"], [], VOCAB), ids(" Ver", "cel")) / 2)


def test_similar_sound_becomes_the_term():
    heard = frames({" Ver": 0.9}, {"sel": 0.7, "cel": 0.1})
    assert recognise(heard) == "Versel"
    assert recognise(heard, "Vercel") == "Vercel"


def test_term_nobody_said_is_not_inserted():
    unlikely = float(np.exp(FLOOR - 1))
    assert recognise(frames({" мама": 0.9}, {" Ver": unlikely}, {"cel": unlikely}), "Vercel") == "мама"
    assert recognise(frames({}, {}, {}), "Vercel", "MegaCook") == ""


def test_spelling_of_the_user_wins():
    words = Hotwords(["MegaCook", "Next.js", "Claude Code", "Swarm it", "CI"], [], VOCAB)
    assert words.respell("Mega cook и nextjs, claude code. ci") == "MegaCook и Next.js, Claude Code. CI"
    assert words.respell("then swarm it, circus") == "then swarm it, circus"


def test_which_terms_are_pushed():
    full, common = _split_terms(["MegaCook", "bam", "context window", "endpoint", "commit"])
    assert full == ["MegaCook", "bam", "context window"]  # "bam" is not on the built-in list, so the user added it
    assert common == ["endpoint"]  # "commit" is left alone: people also say it in Russian
