"""What the system must allow before Golos can work. On Windows there is nothing to allow.

macOS: the microphone, and "accessibility", which covers both noticing the talk key and pressing Cmd+V. Its place in
System Settings has moved: "Accessibility" up to macOS 26, "Device Control and Data Access" in 27.0-27.2,
"System & App Protection Override" since 27.3. There, "Choose Apps" is not enough: macOS then says the app is trusted
but silently drops its key presses and shows it none of the user's.
"""
from __future__ import annotations

import functools
import logging
import os
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)

NOT_ASKED, DENIED, GRANTED = "not asked", "denied", "granted"
_PANES = {"microphone": "Privacy_Microphone", "accessibility": "Privacy_Accessibility"}
_HELP = {
    "microphone": "Системные настройки → Конфиденциальность и безопасность → Микрофон → включите Golos.",
    "accessibility": "Системные настройки → Конфиденциальность и безопасность → Универсальный доступ → включите Golos.",
    "accessibility 27.0": "Системные настройки → Конфиденциальность и безопасность → Device Control and Data Access → "
                          "включите Golos.",
    "accessibility 27.3": "Системные настройки → Конфиденциальность и безопасность → System & App Protection Override → "
                          "«+» → Golos → Override System Protections (не Choose Apps: с ним клавиша и вставка не "
                          "работают). Если Golos уже в списке с Choose Apps, сначала уберите его кнопкой «−».",
}


def permissions() -> dict[str, bool]:
    if sys.platform != "darwin":
        return {"microphone": True, "accessibility": True}
    return {"microphone": microphone_state() == GRANTED, "accessibility": can_control()}


def open_permission(name: str) -> None:
    """Shows the system's own question if it can still be asked, otherwise the right page of System Settings."""
    if sys.platform != "darwin":
        return
    if name == "microphone" and microphone_state() == NOT_ASKED:
        request_microphone()
        return
    if name == "accessibility":
        # Both also put Golos on the list, so that the user only has to switch it on.
        _services().AXIsProcessTrustedWithOptions({_services().kAXTrustedCheckOptionPrompt: True})
        _quartz().CGRequestPostEventAccess()
    subprocess.Popen(["/usr/bin/open", f"x-apple.systempreferences:com.apple.preference.security?{_PANES[name]}"])


def permission_help(name: str) -> str:
    """The clicks that grant it, for this version of the system. "" on Windows."""
    if sys.platform != "darwin":
        return ""
    if name == "accessibility" and _macos() >= (27, 3):
        return _HELP["accessibility 27.3"]
    if name == "accessibility" and _macos() >= (27, 0):
        return _HELP["accessibility 27.0"]
    return _HELP[name]


def restart_needed() -> bool:
    """True if macOS already trusts Golos but still withholds the keyboard: either the user chose "Choose Apps", or the
    right was granted a moment ago and macOS applies it only to a newly started app."""
    return sys.platform == "darwin" and trusted() and not can_control()


def restart() -> bool:
    """Starts Golos again as soon as this process is gone; the caller must quit. False if not run from Golos.app."""
    app = os.environ.get("GOLOS_APP")  # set by the launcher inside Golos.app
    if not app or not Path(app).is_dir():
        return False
    wait_and_open = 'while kill -0 "$0" 2>/dev/null; do sleep 0.2; done; exec /usr/bin/open "$1"'
    subprocess.Popen(["/bin/sh", "-c", wait_and_open, str(os.getpid()), app], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


# --- macOS -----------------------------------------------------------------------------------------


def trusted() -> bool:
    return bool(_services().AXIsProcessTrusted())


def can_control() -> bool:
    """May this app see the talk key and press Cmd+V?"""
    if not trusted():
        return False
    # Only 27.3 separates these; before, this check could be out of date until the app was restarted.
    return _macos() < (27, 3) or bool(_quartz().CGPreflightPostEventAccess())


def microphone_state() -> str:
    from AVFoundation import AVCaptureDevice, AVMediaTypeAudio

    # AVAuthorizationStatus: 0 not determined, 1 restricted, 2 denied, 3 authorized
    status = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
    return {0: NOT_ASKED, 3: GRANTED}.get(status, DENIED)


def request_microphone() -> None:
    from AVFoundation import AVCaptureDevice, AVMediaTypeAudio

    AVCaptureDevice.requestAccessForMediaType_completionHandler_(
        AVMediaTypeAudio, lambda granted: log.info("microphone access: %s", bool(granted)))


@functools.cache
def _macos() -> tuple[int, int]:
    # Asking the system from inside a process can return an older version for compatibility.
    text = subprocess.run(["/usr/bin/sw_vers", "-productVersion"], capture_output=True, text=True).stdout
    major, minor, *_ = (*text.strip().split("."), "0", "0")
    return int(major or 0), int(minor)


def _quartz():
    import Quartz

    return Quartz


def _services():
    import ApplicationServices

    return ApplicationServices
