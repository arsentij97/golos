"""Global push-to-talk hotkey: KEY_NAMES and HotkeyListener for the current system."""
import sys

if sys.platform == "darwin":
    from .hotkey_mac import KEY_NAMES, HotkeyListener
else:
    from .hotkey_win import KEY_NAMES, HotkeyListener

__all__ = ["KEY_NAMES", "HotkeyListener"]
