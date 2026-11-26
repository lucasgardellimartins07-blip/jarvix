"""Garante que só exista um Jarvix rodando.

Sem isto, clicar no start_jarvix.bat com o Jarvix já aberto pelo autostart
sobe uma segunda instância. As duas disputam o microfone e respondem ao mesmo
comando em dobro — e como não há janela de console, nada disso fica evidente.

Usa um mutex nomeado do Windows: ele é liberado pelo sistema operacional
quando o processo morre, inclusive num encerramento forçado. Um arquivo de
lock deixaria lixo para trás depois de um crash.
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

log = logging.getLogger(__name__)

_ERROR_ALREADY_EXISTS = 183
# "Local\" = por sessão de usuário: duas contas no mesmo PC podem cada uma
# rodar o seu Jarvix, o que é o comportamento correto.
_MUTEX_NAME = "Local\\JarvixAssistantSingleInstance"

# Precisa continuar referenciado pelo tempo de vida do processo: se o Python
# coletar o handle, o mutex é liberado e a proteção some.
_handle: wintypes.HANDLE | None = None


def acquire() -> bool:
    """True se conseguiu o lugar; False se já existe outro Jarvix rodando."""
    global _handle

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPCVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE

    _handle = kernel32.CreateMutexW(None, True, _MUTEX_NAME)
    if not _handle:
        log.warning("Não consegui criar o mutex; seguindo sem a proteção.")
        return True

    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        log.info("Já existe um Jarvix rodando nesta sessão.")
        return False
    return True


# --- pedido de parada vindo de outro processo -------------------------------
#
# O assistente de configuração (e o instalador, numa atualização) pedem para o
# Jarvix aberto encerrar sem precisar de taskkill: um evento nomeado do Windows
# que o Jarvix fica esperando numa thread.
_STOP_EVENT_NAME = "Local\\JarvixAssistantStopRequest"
_stop_handle: wintypes.HANDLE | None = None


def watch_stop_request(callback) -> None:  # noqa: ANN001
    """Chama callback() (numa thread) quando alguém pedir para encerrar."""
    import threading

    global _stop_handle
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = [wintypes.LPCVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _stop_handle = kernel32.CreateEventW(None, True, False, _STOP_EVENT_NAME)
    if not _stop_handle:
        log.debug("Sem evento de parada; só o menu da bandeja encerra.")
        return

    def wait() -> None:
        if kernel32.WaitForSingleObject(_stop_handle, 0xFFFFFFFF) == 0:
            log.info("Pedido de encerramento recebido de outro programa.")
            callback()

    threading.Thread(target=wait, name="jarvix-stop-watch", daemon=True).start()


def request_stop() -> bool:
    """Pede para o Jarvix aberto encerrar. False se não havia nenhum rodando."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenEventW(0x0002, False, _STOP_EVENT_NAME)  # EVENT_MODIFY_STATE
    if not handle:
        return False
    kernel32.SetEvent(handle)
    kernel32.CloseHandle(handle)
    return True


def is_running() -> bool:
    """Há um Jarvix aberto nesta sessão?"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenMutexW(0x00100000, False, _MUTEX_NAME)  # SYNCHRONIZE
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True
