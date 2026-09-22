"""Baixa os modelos na instalação, para o primeiro comando não travar 5 minutos.

    python tools/warmup.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.config import load_settings  # noqa: E402


def main() -> int:
    settings = load_settings()
    started = time.monotonic()

    names = sorted({settings.stt.wake_model, settings.stt.command_model})
    total = 1 + len(names) + (1 if settings.speaker.enabled else 0)
    step = 0

    def announce(what: str) -> None:
        nonlocal step
        step += 1
        print(f"[{step}/{total}] {what}")

    announce("Baixando o VAD (Silero)...")
    from silero_vad import load_silero_vad

    load_silero_vad()

    from jarvix.stt import Transcriber

    for name in names:
        announce(f"Baixando o Whisper '{name}' (pode demorar)...")
        Transcriber(name, settings.stt)

    if settings.speaker.enabled:
        announce("Baixando o modelo de voz (ECAPA)...")
        from jarvix.speaker import SpeakerVerifier

        SpeakerVerifier(settings.speaker)._ensure_encoder()  # noqa: SLF001

    print(f"\nModelos prontos em {time.monotonic() - started:.0f}s.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
