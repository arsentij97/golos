"""Start at login: the current user's Run key on Windows, a LaunchAgent on macOS."""
import sys

if sys.platform == "darwin":
    from .autostart_mac import autostart_enabled, set_autostart
else:
    from .autostart_win import autostart_enabled, set_autostart

__all__ = ["autostart_enabled", "set_autostart"]
