from golos.config import Config
from golos.history import History


def test_config_roundtrip_and_bad_values(tmp_path):
    path = tmp_path / "config.json"
    cfg = Config(hotkey=["f9"], replacements={"а": "б"})
    cfg.save(path)
    assert Config.load(path) == cfg
    path.write_text('{"hotkey": "f9", "language": "ru", "unknown": 1}', encoding="utf-8")
    assert Config.load(path) == Config(language="ru")


def test_broken_config_is_kept(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{oops", encoding="utf-8")
    assert Config.load(path) == Config()
    assert (tmp_path / "config.broken.json").read_text(encoding="utf-8") == "{oops"


def test_history():
    h = History(":memory:")
    h.add("Привет мир ", "chrome.exe")
    h.add("Скидка 100%", "code.exe")
    h.add("  ")
    assert [e.text for e in h.recent()] == ["Скидка 100%", "Привет мир"]
    assert [e.text for e in h.recent(query="ПРИВЕТ")] == ["Привет мир"]
    assert [e.text for e in h.recent(query="0%")] == ["Скидка 100%"]
    assert h.recent(query="_") == []
    assert h.words_total() == 4
    h.delete(h.recent()[0].id)
    assert h.words_total() == 2
    h.clear()
    assert h.recent() == []
