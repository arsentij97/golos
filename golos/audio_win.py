"""Windows half of audio.py."""
from __future__ import annotations

import ctypes
from ctypes import wintypes

# The others are only used when WASAPI is missing or refuses to open.
API_ORDER = ("Windows WASAPI", "MME", "Windows DirectSound")
MAX_CHANNELS = None  # WASAPI only opens a microphone with all of its channels
OPEN_FAILED = (
    "Не удалось включить микрофон. Проверьте, что он подключён, не занят другой программой и что доступ "
    "разрешён: Параметры → Конфиденциальность и защита → Микрофон."
)

_ole32 = ctypes.WinDLL("ole32")
_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_ole32.CoInitializeEx.restype = ctypes.c_long


def init_thread() -> None:
    """WASAPI refuses to start on a thread without COM."""
    _ole32.CoInitializeEx(None, 0)


def check_access() -> None:
    """Not needed: opening a forbidden microphone fails by itself."""


_winmm = ctypes.WinDLL("winmm")
_winmm.waveInGetNumDevs.argtypes = []
_winmm.waveInGetNumDevs.restype = wintypes.UINT
_winmm.waveInMessage.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p]
_winmm.waveInMessage.restype = wintypes.DWORD
_WAVE_MAPPER = 0xFFFFFFFF
_DRVM_MAPPER_PREFERRED_GET = 0x2015
_DRV_QUERYFUNCTIONINSTANCEID = 0x0811
_DRV_QUERYFUNCTIONINSTANCEIDSIZE = 0x0812


def device_fingerprint() -> tuple:
    """Identifies the connected microphones and the Windows default one."""
    ids = []
    for i in range(_winmm.waveInGetNumDevs()):
        size = wintypes.DWORD()
        _winmm.waveInMessage(i, _DRV_QUERYFUNCTIONINSTANCEIDSIZE, ctypes.addressof(size), None)
        buf = ctypes.create_unicode_buffer(size.value // 2 + 1)
        _winmm.waveInMessage(i, _DRV_QUERYFUNCTIONINSTANCEID, ctypes.addressof(buf), size.value)
        ids.append(buf.value)
    default, flags = wintypes.DWORD(), wintypes.DWORD()
    _winmm.waveInMessage(
        _WAVE_MAPPER, _DRVM_MAPPER_PREFERRED_GET, ctypes.addressof(default), ctypes.addressof(flags)
    )
    return tuple(ids), default.value
