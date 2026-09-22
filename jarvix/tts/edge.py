"""Vozes neurais da Microsoft via edge-tts.

Qualidade bem acima do SAPI e com ~12 vozes pt-BR para escolher, mas depende
de internet — por isso sempre existe o fallback offline.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import uuid
from pathlib import Path

from ..config import TtsSettings
from .base import TtsError
from .player import play_file

log = logging.getLogger(__name__)


class EdgeTTS:
    name = "edge"

    def __init__(self, settings: TtsSettings) -> None:
        self.voice = settings.voice
        self.rate = settings.rate
        self.volume = settings.volume
        self._temp_dir = Path(tempfile.gettempdir()) / "jarvix-tts"
        self._temp_dir.mkdir(parents=True, exist_ok=True)

    def say(self, text: str) -> None:
        if not text.strip():
            return
        path = self._temp_dir / f"{uuid.uuid4().hex}.mp3"
        try:
            self._synthesize(text, path)
            play_file(path)
        finally:
            path.unlink(missing_ok=True)

    def _synthesize(self, text: str, path: Path) -> None:
        import edge_tts

        async def run() -> None:
            communicate = edge_tts.Communicate(
                text, self.voice, rate=self.rate, volume=self.volume
            )
            await communicate.save(str(path))

        try:
            asyncio.run(run())
        except Exception as exc:
            raise TtsError(f"edge-tts falhou (voz '{self.voice}'): {exc}") from exc

        if not path.exists() or path.stat().st_size == 0:
            raise TtsError("edge-tts devolveu um áudio vazio.")


def list_voices(locale_prefix: str = "pt-BR") -> list[dict[str, str]]:
    """Lista as vozes disponíveis. Usado pelo tools/list_voices.py."""
    import edge_tts

    voices = asyncio.run(edge_tts.list_voices())
    selected = [v for v in voices if v["Locale"].startswith(locale_prefix)]
    return sorted(selected, key=lambda v: v["ShortName"])
