"""Voz offline via SAPI5 do Windows (pyttsx3).

Nesta máquina só existe a "Microsoft Maria Desktop" em pt-BR. Som robótico,
mas funciona sem internet — é o plano B do edge-tts.

Um engine novo é criado a cada fala de propósito: reaproveitar o engine do
pyttsx3 entre chamadas trava o `runAndWait()` com frequência.
"""

from __future__ import annotations

import logging
import threading

from ..config import TtsSettings
from .base import TtsError

log = logging.getLogger(__name__)


class SapiTTS:
    name = "sapi"

    def __init__(self, settings: TtsSettings) -> None:
        self.preferred = settings.sapi_voice.lower()
        self._lock = threading.Lock()

    def say(self, text: str) -> None:
        if not text.strip():
            return
        import pyttsx3

        with self._lock:
            engine = None
            try:
                engine = pyttsx3.init()
                self._select_voice(engine)
                engine.say(text)
                engine.runAndWait()
            except Exception as exc:
                raise TtsError(f"SAPI falhou: {exc}") from exc
            finally:
                if engine is not None:
                    try:
                        engine.stop()
                    except Exception:  # noqa: BLE001 - encerramento best-effort
                        pass

    def _select_voice(self, engine) -> None:  # noqa: ANN001
        try:
            for voice in engine.getProperty("voices"):
                if self.preferred in voice.name.lower():
                    engine.setProperty("voice", voice.id)
                    return
            log.warning("Voz SAPI '%s' não encontrada; usando a padrão.", self.preferred)
        except Exception as exc:  # noqa: BLE001
            log.debug("Não consegui listar vozes SAPI: %s", exc)


def installed_voices() -> list[str]:
    """Nomes das vozes SAPI instaladas. Usado pelo tools/list_voices.py."""
    import pyttsx3

    engine = pyttsx3.init()
    try:
        return [f"{v.name} [{','.join(v.languages) if v.languages else '?'}]" for v in engine.getProperty("voices")]
    finally:
        engine.stop()
