"""Reconhecimento de fala com faster-whisper, rodando 100% offline na CPU.

São dois modelos: um pequeno e barato que fica sempre ouvindo só para achar a
palavra "Jarvix", e um maior que só roda depois que o assistente acordou, para
entender o comando de verdade.
"""

from __future__ import annotations

import logging

import numpy as np

from .audio import normalize_peak
from .config import MODELS_DIR, SttSettings
from .text import normalize

log = logging.getLogger(__name__)

# O Whisper "ouve" coisas no silêncio e no ruído. Estas são as frases-fantasma
# mais comuns em português — vêm das legendas de YouTube no treino dele.
_HALLUCINATIONS = (
    "legendas pela comunidade amara org",
    "amara org",
    "legendado por",
    "legendas por",
    "obrigado por assistir",
    "obrigada por assistir",
    "inscreva se no canal",
    "se inscreva no canal",
    "ate a proxima",
    "muito obrigado",
    "muito obrigada",
)

# Abaixo disso o trecho quase certamente não tinha fala de verdade.
_MAX_NO_SPEECH_PROB = 0.7


class Transcriber:
    """Um modelo Whisper carregado em memória."""

    _supports_hotwords: bool = True

    def __init__(self, model_name: str, settings: SttSettings) -> None:
        import inspect

        from faster_whisper import WhisperModel

        # 'hotwords' só existe no faster-whisper recente. Sem ele o Jarvix
        # ainda funciona, só reconhece a palavra de ativação bem pior.
        self._supports_hotwords = (
            "hotwords" in inspect.signature(WhisperModel.transcribe).parameters
        )
        if settings.hotwords and not self._supports_hotwords:
            log.warning(
                "Esta versão do faster-whisper não aceita 'hotwords'; a detecção "
                "de '%s' vai errar mais. Atualize com: pip install -U faster-whisper",
                settings.hotwords,
            )

        self.model_name = model_name
        self.settings = settings
        MODELS_DIR.mkdir(parents=True, exist_ok=True)

        log.info("Carregando modelo Whisper '%s' (%s)...", model_name, settings.compute_type)
        kwargs = {
            "device": "cpu",
            "compute_type": settings.compute_type,
            "download_root": str(MODELS_DIR),
        }
        try:
            # Usa o que já está em disco: evita uma ida ao HuggingFace a cada
            # boot e faz o Jarvix subir mesmo sem internet.
            self.model = WhisperModel(model_name, local_files_only=True, **kwargs)
        except Exception:
            log.info("Modelo '%s' ainda não está em disco, baixando...", model_name)
            self.model = WhisperModel(model_name, **kwargs)
        log.info("Modelo '%s' pronto.", model_name)

    def transcribe(self, audio: np.ndarray) -> str:
        """Transcreve um trecho de fala (float32, 16 kHz, mono). '' se não houver nada útil."""
        if audio.size == 0:
            return ""

        # Nivelar o trecho antes de transcrever melhora bastante o acerto com
        # microfone fraco — o Whisper foi treinado com áudio bem mais alto.
        audio = normalize_peak(audio)

        options: dict[str, object] = {
            "language": self.settings.language,
            "beam_size": self.settings.beam_size,
            "temperature": 0.0,
            # O VAD já recortou a fala; deixar o filtro do Whisper aqui só atrapalha.
            "vad_filter": False,
            # Evita o Whisper entrar em loop repetindo a frase anterior.
            "condition_on_previous_text": False,
            "no_speech_threshold": 0.6,
        }
        if self.settings.hotwords and self._supports_hotwords:
            options["hotwords"] = self.settings.hotwords

        try:
            segments, _ = self.model.transcribe(audio, **options)
            parts = []
            for segment in segments:
                if segment.no_speech_prob > _MAX_NO_SPEECH_PROB:
                    log.debug("Trecho descartado (no_speech=%.2f)", segment.no_speech_prob)
                    continue
                if segment.avg_logprob < self.settings.min_avg_logprob:
                    log.debug("Trecho descartado (logprob=%.2f)", segment.avg_logprob)
                    continue
                parts.append(segment.text)
        except Exception as exc:
            log.error("Falha ao transcrever com o modelo '%s': %s", self.model_name, exc)
            return ""

        text = " ".join(parts).strip()
        if is_hallucination(text):
            log.debug("Descartado como alucinação do Whisper: %r", text)
            return ""
        return text


def is_hallucination(text: str) -> bool:
    """True se o texto for uma das frases-fantasma típicas do Whisper."""
    clean = normalize(text)
    if not clean:
        return True
    if len(clean) < 2:
        return True
    return any(ghost in clean for ghost in _HALLUCINATIONS)
