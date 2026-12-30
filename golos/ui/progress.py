"""Wording for downloads."""


def size(n: float) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.1f} ГБ".replace(".", ",")
    return f"{n / 1e6:.0f} МБ"


def describe(done: float, total: float) -> str:
    """"26% · 420 МБ из 1,6 ГБ"; without a known total just "420 МБ"."""
    if total <= 0:
        return size(done)
    return f"{min(99, int(100 * done / total)) if done < total else 100}% · {size(done)} из {size(total)}"
