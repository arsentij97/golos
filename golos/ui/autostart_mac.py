"""Start at login on macOS, through a LaunchAgent of the current user. It takes effect at the next login."""
from __future__ import annotations

import os
import plistlib
from pathlib import Path

LABEL = "com.golos.dictation"  # also the bundle id in install.sh
_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _program() -> Path:
    # GOLOS_APP is set by the launcher inside Golos.app
    app = Path(os.environ.get("GOLOS_APP") or Path.home() / "Applications" / "Golos.app")
    return app / "Contents" / "MacOS" / "Golos"


def command() -> str:
    return str(_program())


def autostart_enabled() -> bool:
    try:
        return plistlib.loads(_PLIST.read_bytes()).get("ProgramArguments") == [command()]
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False


def set_autostart(on: bool) -> None:
    """Raises OSError if that is not possible."""
    if not on:
        _PLIST.unlink(missing_ok=True)
        return
    if not _program().is_file():
        raise OSError("Golos.app не найден. Запустите install.sh.")
    _PLIST.parent.mkdir(parents=True, exist_ok=True)
    _PLIST.write_bytes(plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [command()],
        "RunAtLoad": True,
        "ProcessType": "Interactive",
        "LimitLoadToSessionType": "Aqua",
        "AssociatedBundleIdentifiers": [LABEL],  # System Settings then shows "Golos" among the login items
    }))
