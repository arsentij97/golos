"""Puts text at the cursor of whatever program is in the foreground, on the current system."""
import sys

if sys.platform == "darwin":
    from .inject_mac import foreground_app, insert_text, press_enter, wait_for_restore
else:
    from .inject_win import foreground_app, insert_text, press_enter, wait_for_restore

__all__ = ["foreground_app", "insert_text", "press_enter", "wait_for_restore"]
