"""Interface comum dos motores de voz."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


class TtsError(Exception):
    """O motor de voz não conseguiu falar."""


@runtime_checkable
class TextToSpeech(Protocol):
    name: str

    def say(self, text: str) -> None:
        """Fala o texto e só retorna quando terminar (bloqueante)."""
        ...
