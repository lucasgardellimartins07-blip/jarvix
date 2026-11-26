"""Motores de voz do Jarvix."""

from __future__ import annotations

import logging

from ..config import TtsSettings
from .base import TextToSpeech, TtsError
from .edge import EdgeTTS
from .sapi import SapiTTS

log = logging.getLogger(__name__)

# Depois de tantas falhas seguidas, para de tentar o motor principal nesta
# sessão. Sem isso, um edge-tts sem internet custaria vários segundos de
# timeout em cada resposta.
_MAX_PRIMARY_FAILURES = 3


class FallbackTTS:
    """Tenta o motor principal e cai para o reserva se ele falhar."""

    name = "fallback"

    def __init__(self, primary: TextToSpeech, backup: TextToSpeech) -> None:
        self.primary = primary
        self.backup = backup
        self._failures = 0
        self._gave_up = False

    def say(self, text: str) -> None:
        if not self._gave_up:
            try:
                self.primary.say(text)
                self._failures = 0
                return
            except Exception as exc:  # noqa: BLE001 - falar nunca derruba o assistente
                self._failures += 1
                log.warning(
                    "Motor de voz '%s' falhou (%d/%d), usando '%s': %s",
                    self.primary.name,
                    self._failures,
                    _MAX_PRIMARY_FAILURES,
                    self.backup.name,
                    exc,
                )
                if self._failures >= _MAX_PRIMARY_FAILURES:
                    self._gave_up = True
                    log.warning(
                        "Desistindo do '%s' nesta sessão (provavelmente sem internet). "
                        "Reinicie o Jarvix para tentar de novo.",
                        self.primary.name,
                    )
        try:
            self.backup.say(text)
        except Exception as exc:  # noqa: BLE001
            log.error("Nenhum motor de voz funcionou: %s", exc)


def create(settings: TtsSettings) -> TextToSpeech:
    """Motor de voz conforme tts.engine.

    piper -> Piper com SAPI de reserva (os dois offline);
    sapi  -> só SAPI;
    edge  -> edge-tts (ONLINE) com SAPI de reserva. O edge nunca é reserva de
             nenhum outro motor: no modo offline ele simplesmente não é usado.
    """
    if settings.engine == "sapi":
        return SapiTTS(settings)
    if settings.engine == "piper":
        from .piper import PiperTTS

        try:
            return FallbackTTS(PiperTTS(settings), SapiTTS(settings))
        except Exception as exc:  # noqa: BLE001 - sem a voz, segue offline com o SAPI
            log.error("Não consegui carregar o Piper, usando o SAPI: %s", exc)
            return SapiTTS(settings)
    return FallbackTTS(EdgeTTS(settings), SapiTTS(settings))


__all__ = ["EdgeTTS", "FallbackTTS", "SapiTTS", "TextToSpeech", "TtsError", "create"]
