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
