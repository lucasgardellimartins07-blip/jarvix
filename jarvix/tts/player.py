"""Toca um arquivo de áudio pelo MCI do Windows.

O edge-tts só entrega MP3, e o `winsound` embutido só toca WAV. O MCI
(winmm.dll) já vem no Windows e toca MP3 sem nenhuma dependência extra.
"""

from __future__ import annotations

import contextlib
import ctypes
import uuid
from ctypes import wintypes
from pathlib import Path

from .base import TtsError

_winmm = ctypes.WinDLL("winmm.dll")
_winmm.mciSendStringW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.UINT, wintypes.HANDLE]
_winmm.mciSendStringW.restype = wintypes.DWORD
_winmm.mciGetErrorStringW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.UINT]
_winmm.mciGetErrorStringW.restype = wintypes.BOOL


def _mci(command: str) -> str:
    buffer = ctypes.create_unicode_buffer(512)
    code = _winmm.mciSendStringW(command, buffer, 511, None)
    if code:
        message = ctypes.create_unicode_buffer(512)
        _winmm.mciGetErrorStringW(code, message, 511)
        raise TtsError(f"MCI falhou ({command.split(maxsplit=1)[0]}): {message.value or code}")
    return buffer.value


def play_file(path: Path) -> None:
    """Toca o arquivo e bloqueia até o fim."""
    alias = f"jarvix_{uuid.uuid4().hex[:8]}"
    _mci(f'open "{path}" type mpegvideo alias {alias}')
    try:
        _mci(f"play {alias} wait")
    finally:
        with contextlib.suppress(TtsError):
            _mci(f"close {alias}")
