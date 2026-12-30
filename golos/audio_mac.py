"""macOS half of audio.py."""
from __future__ import annotations

import ctypes

API_ORDER = ("Core Audio",)
MAX_CHANNELS = 2  # audio interfaces and virtual devices can have dozens, mostly silent
OPEN_FAILED = (
    "Не удалось включить микрофон. Проверьте, что он подключён, и что Golos разрешён доступ: "
    "Системные настройки → Конфиденциальность и безопасность → Микрофон."
)
DENIED = (
    "Нет доступа к микрофону. Включите Golos: Системные настройки → Конфиденциальность и безопасность → Микрофон."
)
ASKING = "Разрешите Golos доступ к микрофону в окне macOS и попробуйте ещё раз."


def init_thread() -> None:
    """Core Audio needs no preparation."""


def check_access() -> None:
    """Without permission macOS records silence and reports no error, so ask first."""
    from . import permissions

    state = permissions.microphone_state()
    if state == permissions.NOT_ASKED:
        permissions.request_microphone()
        raise RuntimeError(ASKING)
    if state != permissions.GRANTED:
        raise RuntimeError(DENIED)


class _Address(ctypes.Structure):
    """AudioObjectPropertyAddress"""

    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


_SYSTEM_OBJECT = 1
_core_audio = None


def _property(selector: bytes) -> bytes:
    """A global property of the audio system, as raw bytes; empty on any error."""
    global _core_audio
    if _core_audio is None:
        lib = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        address, size, none = ctypes.POINTER(_Address), ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p
        lib.AudioObjectGetPropertyDataSize.argtypes = [ctypes.c_uint32, address, ctypes.c_uint32, none, size]
        lib.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
        lib.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, address, ctypes.c_uint32, none, size, none]
        lib.AudioObjectGetPropertyData.restype = ctypes.c_int32
        _core_audio = lib
    address = _Address(int.from_bytes(selector, "big"), int.from_bytes(b"glob", "big"), 0)
    size = ctypes.c_uint32()
    if _core_audio.AudioObjectGetPropertyDataSize(_SYSTEM_OBJECT, address, 0, None, size) or not size.value:
        return b""
    data = ctypes.create_string_buffer(size.value)
    if _core_audio.AudioObjectGetPropertyData(_SYSTEM_OBJECT, address, 0, None, size, data):
        return b""
    return data.raw[:size.value]


def device_fingerprint() -> tuple:
    """Identifies the connected audio devices and the default microphone."""
    return _property(b"dev#"), _property(b"dIn ")
