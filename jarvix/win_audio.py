"""Pergunta direto ao Windows qual é o microfone padrão neste momento.

O PortAudio (por baixo do sounddevice) só lê a lista de dispositivos quando é
inicializado, então sozinho ele nunca percebe que o padrão mudou. A API Core
Audio do Windows responde sempre com o valor atual, e barato o bastante para
consultar de tempos em tempos.
"""

from __future__ import annotations

import contextlib
import ctypes
from ctypes import POINTER, c_void_p
from ctypes.wintypes import DWORD

import comtypes
from comtypes import CLSCTX_INPROC_SERVER, COMMETHOD, GUID, HRESULT, IUnknown

_CLSID_MM_DEVICE_ENUMERATOR = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_E_CAPTURE = 1
_E_CONSOLE = 0


class _IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    # A ordem precisa ser a da vtable, mesmo nos métodos que não usamos.
    _methods_ = [
        COMMETHOD([], HRESULT, "Activate"),
        COMMETHOD([], HRESULT, "OpenPropertyStore"),
        # c_void_p em vez de LPWSTR: a string é alocada pelo Windows e precisa
        # ser liberada aqui, senão cada consulta vaza um pouco de memória.
        COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(c_void_p), "id")),
        COMMETHOD([], HRESULT, "GetState"),
    ]


class _IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        COMMETHOD([], HRESULT, "EnumAudioEndpoints"),
        COMMETHOD(
            [],
            HRESULT,
            "GetDefaultAudioEndpoint",
            (["in"], DWORD, "data_flow"),
            (["in"], DWORD, "role"),
            (["out"], POINTER(POINTER(_IMMDevice)), "device"),
        ),
    ]


class DefaultMicProbe:
    """Lê o id do microfone padrão. Crie e use sempre na mesma thread."""

    def __init__(self) -> None:
        # Importar o comtypes só inicializa o COM na thread que importou.
        # OSError aqui é a thread já estar em outro modo, o que também serve.
        with contextlib.suppress(OSError):
            comtypes.CoInitialize()
        self._enumerator = comtypes.CoCreateInstance(
            _CLSID_MM_DEVICE_ENUMERATOR,
            interface=_IMMDeviceEnumerator,
            clsctx=CLSCTX_INPROC_SERVER,
        )

    def current_id(self) -> str | None:
        """Id do microfone padrão agora, ou None se o Windows não tiver nenhum."""
        try:
            device = self._enumerator.GetDefaultAudioEndpoint(_E_CAPTURE, _E_CONSOLE)
            pointer = device.GetId()
        except comtypes.COMError:
            return None
        try:
            return ctypes.wstring_at(pointer)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(c_void_p(pointer))
