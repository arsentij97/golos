import pytest

from golos.config import Config
from golos.text import process


def run(raw, **kw):
    return process(raw, Config(**kw))


@pytest.mark.parametrize("raw, expected", [
    ("Привет, как дела?", "Привет, как дела? "),
    ("Эм, привет.", "Привет. "),
    ("Я думаю, эээ, что это работает.", "Я думаю, что это работает. "),
    ("Готово. Ммм, поехали дальше.", "Готово. Поехали дальше. "),
    ("Um, let's go.", "Let's go. "),
    ("Это длинный э-э-э текст", "Это длинный текст"),
    ("Эмма купила хамон и эхо", "Эмма купила хамон и эхо"),
    ("Ну, типа да.", "Ну, типа да. "),
    ("5 мм и 10 мм", "5 мм и 10 мм"),
    ("Хм, интересно", "Хм, интересно"),
    ("Эээ.", ""),
    ("...", ""),
    ("", ""),
])
def test_fillers(raw, expected):
    assert run(raw).text == expected


def test_fillers_can_be_disabled():
    assert run("Эм, привет", remove_fillers=False).text == "Эм, привет"


@pytest.mark.parametrize("raw, expected", [
    ("Привет. Новая строка. Как дела?", "Привет.\nКак дела? "),
    ("купи молоко новая строка купи хлеб", "Купи молоко\nКупи хлеб"),
    ("Первое, новый абзац, второе", "Первое\n\nВторое"),
    ("First. New line. Second", "First.\nSecond"),
    ("First. New paragraph. Second", "First.\n\nSecond"),
    ("We have a new line of products", "We have a new line of products"),
])
def test_line_commands(raw, expected):
    assert run(raw).text == expected


@pytest.mark.parametrize("raw, text", [
    ("Скоро буду. Нажми энтер.", "Скоро буду."),
    ("on my way, press enter", "on my way"),
    ("Нажми Enter", ""),
])
def test_press_enter(raw, text):
    result = run(raw)
    assert (result.text, result.press_enter) == (text, True)


def test_press_enter_only_at_the_end():
    result = run("Нажми энтер и подожди.")
    assert not result.press_enter and result.text == "Нажми энтер и подожди. "


def test_commands_can_be_disabled():
    assert run("Новая строка", voice_commands=False).text == "Новая строка"


def test_replacements():
    table = {"моя почта": "me@example.com", "верcел": "Vercel", "гит хаб": "GitHub", "гит": "Git"}
    assert run("Моя почта.", replacements=table).text == "me@example.com"
    assert run("Залей на гит  хаб, потом гит пуш", replacements=table).text == "Залей на GitHub, потом Git пуш"
    assert run("цифровой гитарист", replacements=table).text == "цифровой гитарист"


def test_replacement_is_inserted_literally():
    assert run("путь", replacements={"путь": r"C:\new\1"}).text == r"C:\new\1"
    assert run("подпись", replacements={"подпись": "С уважением,\nиван"}).text == "С уважением,\nиван"


@pytest.mark.parametrize("raw, expected", [
    ("Задеплой на Versel, потом", "Задеплой на Vercel, потом"),
    ("задеплой на версил", "задеплой на Vercel"),
    ("открой vercel", "открой Vercel"),
    ("новая версия и версии", "новая версия и версии"),
    ("сделай commits", "сделай commits"),
    ("дай удочку, удочка", "дай удочку, Удочка"),
    ("открой claude code", "открой Claude Code"),
    ("наша фирма", "наша фирма"),
    ("обнови Redme", "обнови README"),
])
def test_dictionary(raw, expected):
    assert run(raw, dictionary=["Vercel", "commit", "Удочка", "Claude Code", "Figma", "README"]).text == expected


@pytest.mark.parametrize("raw, expected", [
    ("Zergid, сделай лендинг", "Zerg it, сделай лендинг"),
    ("Мега кук, мега сворм", "MegaCook, Mega Swarm"),
    ("Claude код упал.", "Claude Code упал. "),
    ("Зерг ит!", "Zerg it! "),
])
def test_known_misspellings(raw, expected):
    assert run(raw).text == expected


def test_user_word_beats_a_known_fix():
    assert run("открой Zirkal", dictionary=["Zirkal"]).text == "открой Zirkal"


def test_polish_sees_only_prose():
    seen = []

    def polish(text):
        seen.append(text)
        return text.upper()

    cfg = Config(replacements={"МОЯ ПОЧТА": "me@example.com"})
    result = process("Первое. Новая строка. моя почта тут, нажми энтер", cfg, polish)
    assert seen == ["Первое.", "моя почта тут"]
    assert result.text == "ПЕРВОЕ.\nme@example.com ТУТ" and result.press_enter
    seen.clear()
    process("Эээ.", cfg, polish)
    assert seen == []
