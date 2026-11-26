"""Normalização de texto compartilhada pelo wake word e pelo casamento de comandos.

"Ativar o Modo Trabalho!" e "ativar modo trabalho" precisam virar a mesma coisa.
"""

from __future__ import annotations

import re

from .textfold import ascii_fold

_NON_ALNUM = re.compile(r"[^a-z0-9\s]")
_SPACES = re.compile(r"\s+")

# Palavras de enchimento que o usuário fala mas não mudam o comando.
FILLERS = frozenset({"o", "a", "os", "as", "um", "uma", "por", "favor", "pra", "para", "ai", "e"})


def normalize(text: str) -> str:
    """Minúsculas, sem acentos, sem pontuação, espaços colapsados."""
    if not text:
        return ""
    lowered = ascii_fold(text).lower()
    return _SPACES.sub(" ", _NON_ALNUM.sub(" ", lowered)).strip()


def tokens(text: str) -> list[str]:
    return normalize(text).split()


def strip_fillers(text: str) -> str:
    """Remove artigos e muletas. Só usado se a frase sobrar com conteúdo."""
    kept = [t for t in tokens(text) if t not in FILLERS]
    return " ".join(kept) if kept else normalize(text)
