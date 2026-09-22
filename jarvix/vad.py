"""Detecção de fala (VAD) com o Silero.

Junta os blocos de 32 ms vindos do microfone em frases completas: começa a
gravar quando detecta voz e fecha o trecho depois de um tanto de silêncio.
Sem isso o Whisper rodaria em cima de silêncio e alucinaria texto.
"""

from __future__ import annotations

import logging
from collections import deque

import numpy as np

from .config import AudioSettings

log = logging.getLogger(__name__)


class SpeechSegmenter:
    def __init__(self, settings: AudioSettings) -> None:
        import warnings

        import torch  # import tardio: o torch demora ~2 s para carregar

        self._torch = torch
        with warnings.catch_warnings():
            # O silero-vad ainda carrega via torch.jit; o aviso de depreciação
            # é do torch, não temos o que fazer, e só polui a saída.
            warnings.filterwarnings("ignore", category=FutureWarning)
            from silero_vad import load_silero_vad

            self.model = load_silero_vad()
        self.settings = settings

        block_ms = settings.block_size / settings.sample_rate * 1000
        self._silence_limit = max(1, round(settings.silence_ms / block_ms))
        self._min_blocks = max(1, round(settings.min_speech_ms / block_ms))
        self._max_blocks = max(1, round(settings.max_speech_ms / block_ms))
        pre_roll_blocks = max(1, round(settings.pre_roll_ms / block_ms))

        # Guarda um pedacinho de áudio ANTES do gatilho, senão a primeira
        # sílaba da palavra é cortada fora.
        self._pre_roll: deque[np.ndarray] = deque(maxlen=pre_roll_blocks)
        self._speech: list[np.ndarray] = []
        self._silence_run = 0
        self._triggered = False

    def reset(self) -> None:
        self.model.reset_states()
        self._pre_roll.clear()
        self._speech.clear()
        self._silence_run = 0
        self._triggered = False

    def push(self, block: np.ndarray) -> np.ndarray | None:
        """Alimenta um bloco. Retorna a frase completa quando ela termina."""
        try:
            prob = self.model(self._torch.from_numpy(block), self.settings.sample_rate).item()
        except Exception as exc:  # pragma: no cover - bloco malformado
            log.debug("VAD falhou num bloco: %s", exc)
            return None

        is_speech = prob >= self.settings.vad_threshold

        if not self._triggered:
            self._pre_roll.append(block)
            if is_speech:
                self._triggered = True
                self._speech = list(self._pre_roll)
                self._pre_roll.clear()
                self._silence_run = 0
            return None

        self._speech.append(block)
        if is_speech:
            self._silence_run = 0
        else:
            self._silence_run += 1

        if self._silence_run >= self._silence_limit:
            return self._finish()
        if len(self._speech) >= self._max_blocks:
            log.debug("Frase atingiu o tamanho máximo, cortando.")
            return self._finish()
        return None

    def flush(self) -> np.ndarray | None:
        """Fecha à força a frase que está pendente.

        Uma frase só é emitida depois de `silence_ms` de silêncio. Quando o
        áudio simplesmente acaba — gravação de duração fixa, fim do stream —
        esse silêncio nunca chega e a frase ficaria presa no buffer para
        sempre. Ao vivo isso não acontece, porque o microfone segue mandando
        blocos; mas em qualquer análise de arquivo é obrigatório chamar isto
        no fim.
        """
        if not self._triggered:
            return None
        return self._finish()

    def _finish(self) -> np.ndarray | None:
        # Desconta o silêncio final na hora de medir se o trecho vale a pena.
        spoken_blocks = len(self._speech) - self._silence_run
        audio = np.concatenate(self._speech) if self._speech else None
        self.reset()

        if audio is None or spoken_blocks < self._min_blocks:
            return None
        return audio
