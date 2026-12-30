"""Start with Windows, through the current user's Run key."""
from __future__ import annotations

import sys
from pathlib import Path

if sys.platform == "win32":
    import winreg

_NAME = "Golos"
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Task Manager's "Startup apps" page keeps its on/off switch here; an odd first byte means off.
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


class _Registry:
    """The few HKCU operations needed here, so tests can swap in a fake."""

    def get(self, key: str, name: str) -> str | bytes | None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return winreg.QueryValueEx(k, name)[0]
        except FileNotFoundError:
            return None

    def set(self, key: str, name: str, value: str) -> None:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)

    def delete(self, key: str, name: str) -> None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, name)
        except FileNotFoundError:
            pass


_registry = _Registry()


def command() -> str:
    return f'"{Path(sys.prefix) / "Scripts" / "pythonw.exe"}" -m golos'


def autostart_enabled() -> bool:
    """True only if Windows would really start this copy of the app."""
    value = _registry.get(_RUN, _NAME)
    if not isinstance(value, str) or value.lower() != command().lower():
        return False
    approved = _registry.get(_APPROVED, _NAME)
    return not (isinstance(approved, bytes) and approved and approved[0] & 1)


def set_autostart(on: bool) -> None:
    """Raises OSError if the registry refuses the change."""
    if on:
        _registry.set(_RUN, _NAME, command())
        _registry.delete(_APPROVED, _NAME)  # otherwise a switch-off in Task Manager would still win
    else:
        _registry.delete(_RUN, _NAME)
