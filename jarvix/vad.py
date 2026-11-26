"""Detecção de fala (VAD) com o Silero.

Junta os blocos de 32 ms vindos do microfone em frases completas: começa a
gravar quando detecta voz e fecha o trecho depois de um tanto de silêncio.
Sem isso o Whisper rodaria em cima de silêncio e alucinaria texto.

Quando a fala passa de `max_speech_ms` sem pausa longa o bastante, o trecho é
cortado à força. Com `cut_search_ms: 0` (o comportamento antigo) o corte cai
exatamente no limite — muitas vezes no meio de uma palavra, que o Whisper
então erra nos dois lados. Com `cut_search_ms` > 0 o corte vai para a pausa
mais longa dentro dessa janela final, e o que vem depois dela é carregado
para o próximo trecho: nenhuma amostra é perdida nem repetida.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass

import numpy as np

from .config import AudioSettings

log = logging.getLogger(__name__)


@dataclass
class CutInfo:
    """Como o último trecho emitido foi fechado (para diagnóstico e benchmark)."""

    forced: bool  # True = atingiu max_speech_ms; False = silêncio ou flush()
    in_speech: bool  # corte forçado sem achar pausa (pode partir palavra)
    trailing_silence_blocks: int  # blocos de silêncio no fim do trecho emitido
    carried_blocks: int  # blocos passados adiante para o próximo trecho


def load_vad_model():  # noqa: ANN201
    """Carrega o Silero VAD sem depender do caminho do arquivo.

    O load_silero_vad() passa o caminho para o torch.jit, que usa fopen() em
    C e não abre pastas com acento no Windows ("C:\\Users\\João\\...",
    "Instalação"). Medido: o Jarvix instalado em "C:\\DEV\\Jarvix Instalação
    Teste" não iniciava. Lendo os bytes pelo Python (que lida com Unicode) e
    entregando um BytesIO ao torch.jit, funciona em qualquer pasta.
    """
    import io
    import warnings
    from importlib import resources

    import torch

    data = resources.files("silero_vad").joinpath("data", "silero_vad.jit").read_bytes()
    with warnings.catch_warnings():
        # O silero-vad ainda é TorchScript; o aviso de depreciação é do torch.
        warnings.filterwarnings("ignore", category=FutureWarning)
        warnings.filterwarnings("ignore", category=DeprecationWarning)
        model = torch.jit.load(io.BytesIO(data), map_location=torch.device("cpu"))
    model.eval()
    return model


class SpeechSegmenter:
    def __init__(self, settings: AudioSettings, model=None) -> None:  # noqa: ANN001
        import torch  # import tardio: o torch demora ~2 s para carregar

        self._torch = torch
        if model is None:
            model = load_vad_model()
        # `model` pode ser trocado nos testes por um VAD falso determinístico.
        self.model = model
        self.settings = settings

        block_ms = settings.block_size / settings.sample_rate * 1000
        self._silence_limit = max(1, round(settings.silence_ms / block_ms))
        self._min_blocks = max(1, round(settings.min_speech_ms / block_ms))
        self._max_blocks = max(1, round(settings.max_speech_ms / block_ms))
        self._cut_search = max(0, round(getattr(settings, "cut_search_ms", 0) / block_ms))
        pre_roll_blocks = max(1, round(settings.pre_roll_ms / block_ms))

        # Guarda um pedacinho de áudio ANTES do gatilho, senão a primeira
        # sílaba da palavra é cortada fora.
        self._pre_roll: deque[np.ndarray] = deque(maxlen=pre_roll_blocks)
        self._pre_roll_probs: deque[float] = deque(maxlen=pre_roll_blocks)
        self._speech: list[np.ndarray] = []
        self._probs: list[float] = []
        self._silence_run = 0
        self._triggered = False
        self.last_cut: CutInfo | None = None

    def reset(self) -> None:
        self.model.reset_states()
        self._clear()

    def _clear(self) -> None:
        self._pre_roll.clear()
        self._pre_roll_probs.clear()
        self._speech = []
        self._probs = []
        self._silence_run = 0
        self._triggered = False

    def push(self, block: np.ndarray) -> np.ndarray | None:
        """Alimenta um bloco. Retorna a frase completa quando ela termina."""
        try:
            prob = float(self.model(self._torch.from_numpy(block), self.settings.sample_rate).item())
        except Exception as exc:  # pragma: no cover - bloco malformado
            log.debug("VAD falhou num bloco: %s", exc)
            return None

        is_speech = prob >= self.settings.vad_threshold

        if not self._triggered:
            self._pre_roll.append(block)
            self._pre_roll_probs.append(prob)
            if is_speech:
                self._triggered = True
                self._speech = list(self._pre_roll)
                self._probs = list(self._pre_roll_probs)
                self._pre_roll.clear()
                self._pre_roll_probs.clear()
                self._silence_run = 0
            return None

        self._speech.append(block)
        self._probs.append(prob)
        if is_speech:
            self._silence_run = 0
        else:
            self._silence_run += 1

        if self._silence_run >= self._silence_limit:
            return self._finish(forced=False)
        if len(self._speech) >= self._max_blocks:
            if self._cut_search > 0:
                return self._cut_at_pause()
            log.debug("Frase atingiu o tamanho máximo, cortando.")
            return self._finish(forced=True)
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
        return self._finish(forced=False)

    def _finish(self, forced: bool) -> np.ndarray | None:
        # Desconta o silêncio final na hora de medir se o trecho vale a pena.
        spoken_blocks = len(self._speech) - self._silence_run
        self.last_cut = CutInfo(forced, forced, self._silence_run, 0)
        audio = np.concatenate(self._speech) if self._speech else None
        self.reset()

        if audio is None or spoken_blocks < self._min_blocks:
            return None
        return audio

    def _cut_at_pause(self) -> np.ndarray | None:
        """Corta no meio da pausa mais longa da janela final e carrega o resto.

        Sem pausa nenhuma (fala corrida), corta no bloco de menor
        probabilidade de voz — o ponto menos ruim que dá para achar.
        """
        total = len(self._speech)
        start = max(self._min_blocks, total - self._cut_search)
        threshold = self.settings.vad_threshold

        best_start, best_len = -1, 0
        run_start, run_len = -1, 0
        for index in range(start, total):
            if self._probs[index] < threshold:
                if run_len == 0:
                    run_start = index
                run_len += 1
                # ">=" faz o empate ficar com a pausa mais recente.
                if run_len >= best_len:
                    best_start, best_len = run_start, run_len
            else:
                run_len = 0

        if best_len > 0:
            cut = best_start + (best_len + 1) // 2
            in_speech = False
        else:
            window = self._probs[start:total]
            # Último mínimo da janela: carrega o mínimo possível adiante.
            offset = len(window) - 1 - int(np.argmin(window[::-1]))
            cut = start + offset + 1
            in_speech = True
            log.debug("Fala corrida sem pausa em %d ms: corte dentro da fala.",
                      self._cut_search * self.settings.block_size * 1000 // self.settings.sample_rate)

        head, tail = self._speech[:cut], self._speech[cut:]
        head_probs, tail_probs = self._probs[:cut], self._probs[cut:]
        trailing = 0
        for p in reversed(head_probs):
            if p >= threshold:
                break
            trailing += 1
        self.last_cut = CutInfo(True, in_speech, trailing, len(tail))

        # O áudio é contínuo: o estado do VAD NÃO é zerado aqui.
        self._clear()
        if tail:
            self._triggered = True
            self._speech = tail
            self._probs = tail_probs
            for p in reversed(tail_probs):
                if p >= threshold:
                    break
                self._silence_run += 1

        if len(head) - trailing < self._min_blocks:
            return None
        return np.concatenate(head)
