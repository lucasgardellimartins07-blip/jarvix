"""Reconhecimento de fala 100% local: interface comum e os motores.

O resto do Jarvix só conhece `Transcriber` (transcribe / transcribe_detailed)
e `create_transcriber()`. Os filtros (silêncio, confiança, frase-fantasma) e a
recuperação de trecho que volta vazio ficam aqui, iguais para todo motor; cada
motor só implementa `_raw_decode()`:

  whispercpp      whisper.cpp nativo (jarvix/bin/whispercpp/), CPU ou GPU via
                  Vulkan/CUDA, escolhida por jarvix/hardware.py com fallback
                  automático para a CPU. Modelos ggml em models/whispercpp/.

O faster-whisper/CTranslate2 foi o motor até 25/11/2026 e foi removido depois
de o whisper.cpp igualar ou superar seus resultados no conjunto de teste
reservado (ver README). A base continua desacoplada: outro motor só precisa
implementar `_raw_decode()`.

São dois modelos: um que fica sempre ouvindo só para achar a palavra "Jarvix"
e um para o comando; quando são iguais, o mesmo objeto é reaproveitado.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from .audio import normalize_peak
from .config import SttSettings
from .text import normalize

log = logging.getLogger(__name__)

# O Whisper "ouve" coisas no silêncio e no ruído. Estas são as frases-fantasma
# mais comuns em português — vêm das legendas de YouTube no treino dele.
_HALLUCINATIONS = (
    "legendas pela comunidade amara org",
    "legendas pela comunidade de amara org",
    "legendas pela comunidade",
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

# Um segmento só é "frase-fantasma" se ela ocupar ao menos esta fração dele.
# Antes o teste era no texto INTEIRO: um ditado de 70 palavras com um
# "Legendas pela comunidade de Amara.org" grudado no fim era jogado fora todo.
_PHANTOM_MIN_SHARE = 0.5

# A janela de áudio que o Whisper processa de uma vez.
_WINDOW_S = 30.0

# Fala normal em português tem 2 a 3 palavras por segundo. Um trecho longo com
# menos que isto voltou "quase vazio" (caso medido: um "é" para 28 s de fala).
_MIN_WORDS_PER_S = 0.3


class ModelMissingError(RuntimeError):
    """O modelo Whisper pedido não está em models/ (e o Jarvix não baixa sozinho)."""


class Transcriber:
    """Interface comum: um modelo de reconhecimento carregado em memória."""

    backend = "base"

    def __init__(self, model_name: str, settings: SttSettings) -> None:
        self.model_name = model_name
        self.settings = settings
        self.device = "cpu"

    def describe(self) -> str:
        return f"{self.backend} {self.model_name} ({self.device})"

    def _raw_decode(self, audio: np.ndarray) -> list:
        """Uma passada do modelo: objetos com .text, .avg_logprob, .no_speech_prob."""
        raise NotImplementedError

    def transcribe(self, audio: np.ndarray) -> str:
        """Transcreve um trecho de fala (float32, 16 kHz, mono). '' se não houver nada útil."""
        return self.transcribe_detailed(audio).text

    def transcribe_detailed(self, audio: np.ndarray) -> Transcription:
        """Como transcribe(), mas conta também o que foi descartado e por quê.

        Usado pelo tools/transcribe.py para mostrar o que o Whisper ouviu de
        verdade, inclusive trechos que o Jarvix joga fora.
        """
        if audio.size == 0:
            return Transcription("", [], "áudio vazio")

        duration_s = audio.size / 16000
        # Nivelar o trecho antes de transcrever melhora bastante o acerto com
        # microfone fraco — o Whisper foi treinado com áudio bem mais alto.
        audio = normalize_peak(audio)

        try:
            segments = self._decode(audio)
        except Exception as exc:
            log.error("Falha ao transcrever com o modelo '%s': %s", self.model_name, exc)
            return Transcription("", [], f"erro: {exc}")

        retried = False
        retry_ms = max(0, int(self.settings.empty_retry_lead_ms or 0))
        min_s = float(self.settings.empty_retry_min_s or 0)
        words = _word_count(segments)
        # "Vazio" = o Whisper pulou a janela inteira (nenhum segmento) ou
        # sobrou um fiapo (menos de 0,3 palavra/s) — e não porque os NOSSOS
        # filtros descartaram o que veio: aí o texto era ruim mesmo.
        judged = any(s.discarded and s.discard_reason != _PHANTOM_REASON for s in segments)
        sparse = not segments or (not judged and words < duration_s * _MIN_WORDS_PER_S)
        if (sparse and retry_ms and min_s and duration_s >= min_s
                and duration_s + retry_ms / 1000 <= _WINDOW_S):
            # O VAD achou fala aqui. Caso medido: trecho cortado colado na fala
            # (no_speech ~0,6 no início) que o Whisper descartou inteiro. Com
            # silêncio antes, ele transcreve. Os filtros continuam valendo, e
            # só fica a retentativa se ela trouxer mais palavras.
            lead = np.zeros(retry_ms * 16, dtype=np.float32)
            try:
                again = self._decode(np.concatenate([lead, audio]))
                retried = True
                if _word_count(again) > words:
                    segments = again
            except Exception as exc:  # noqa: BLE001
                log.error("Falha na retentativa com o modelo '%s': %s", self.model_name, exc)
            log.info("Trecho de %.1fs voltou com %d palavra(s); retentativa com %d ms de silêncio antes: %d.",
                     duration_s, words, retry_ms, _word_count(segments))

        if not segments and min_s and duration_s >= min_s:
            # Com o VAD dizendo que havia fala, isso é perda de texto: avisa.
            log.warning("Trecho de %.1fs com fala no VAD ficou sem nenhum texto do Whisper "
                        "(janela descartada como silêncio%s).", duration_s,
                        ", mesmo na retentativa" if retried else "")

        text = " ".join(seg.text for seg in segments if not seg.discarded).strip()
        if not text or len(normalize(text)) < 2:
            phantom = any(s.discard_reason == _PHANTOM_REASON for s in segments)
            return Transcription("", segments, "frase-fantasma do Whisper" if phantom else "nada útil")
        return Transcription(text, segments, "")

    def _decode(self, audio: np.ndarray) -> list[SegmentInfo]:
        """Uma passada do modelo, já com os filtros por segmento aplicados."""
        segments: list[SegmentInfo] = []
        for segment in self._raw_decode(audio):
            reason = ""
            if segment.no_speech_prob > _MAX_NO_SPEECH_PROB:
                log.debug("Trecho descartado (no_speech=%.2f)", segment.no_speech_prob)
                reason = f"parece silêncio (no_speech {segment.no_speech_prob:.2f})"
            elif segment.avg_logprob < self.settings.min_avg_logprob:
                log.debug("Trecho descartado (logprob=%.2f)", segment.avg_logprob)
                reason = f"confiança baixa (logprob {segment.avg_logprob:.2f})"
            elif is_hallucination(segment.text):
                log.debug("Descartado como alucinação do Whisper: %r", segment.text)
                reason = _PHANTOM_REASON
            segments.append(SegmentInfo(segment.text.strip(), segment.avg_logprob, segment.no_speech_prob, reason))
        return segments


class WhisperCppTranscriber(Transcriber):
    """whisper.cpp nativo, na GPU (Vulkan/CUDA) quando compensa, senão na CPU.

    Fallback automático e registrado no log: GPU ausente, driver sem Vulkan,
    VRAM insuficiente, GPU medida mais lenta que a CPU, falha ao carregar na
    GPU ou erro durante a transcrição -> recarrega na CPU e continua.
    """

    backend = "whispercpp"

    def __init__(self, model_name: str, settings: SttSettings, allow_download: bool = False) -> None:
        from . import hardware
        from .stt_whispercpp import WhisperCppError, WhisperCppModel, model_path

        super().__init__(model_name, settings)
        self._error_type = WhisperCppError
        self._model_cls = WhisperCppModel
        self.path = model_path(model_name, settings.quant)
        if not self.path.exists():
            raise ModelMissingError(
                f"O modelo whisper.cpp '{self.path.name}' não está em {self.path.parent}. O Jarvix funciona "
                "offline e não baixa nada sozinho. Prepare-o uma vez, com internet:  "
                f".venv\\Scripts\\python tools\\warmup.py --whispercpp {model_name}"
                + (f" --quant {settings.quant}" if settings.quant else "")
            )
        choice = hardware.choose_device(self.path, settings.device, settings.gpu_device, settings.cpu_threads)
        self.threads = choice.threads
        self.fallback_reason = ""
        log.info("Reconhecimento: whisper.cpp '%s' -> %s (%s).", self.path.name,
                 "GPU" if choice.use_gpu else "CPU", choice.reason)
        self.model = None
        if choice.use_gpu and choice.gpu is not None:
            try:
                model = WhisperCppModel(self.path, use_gpu=True, gpu_device=choice.gpu.ordinal,
                                        flash_attn=settings.flash_attn)
                if model.on_gpu:
                    self.model = model
                    self.device = f"gpu:{choice.gpu.backend}:{choice.gpu.description}"
                else:
                    model.close()
                    self._fall_back("a GPU não inicializou no whisper.cpp")
            except WhisperCppError as exc:
                self._fall_back(f"falha ao carregar na GPU: {exc}")
        else:
            self.fallback_reason = choice.reason
        if self.model is None:
            self.model = WhisperCppModel(self.path, use_gpu=False, flash_attn=settings.flash_attn)
            self.device = "cpu"
        log.info("Modelo '%s' pronto (%s, %d threads).", self.path.name, self.device, self.threads)

    def _fall_back(self, reason: str) -> None:
        self.fallback_reason = reason
        log.warning("Reconhecimento voltou para a CPU: %s", reason)

    def describe(self) -> str:
        return f"whispercpp {self.path.name} ({self.device})"

    def _audio_ctx(self, n_samples: int) -> int:
        """stt.audio_ctx: 0 = janela inteira; -1 = proporcional à fala (+margem)."""
        value = int(self.settings.audio_ctx or 0)
        if value >= 0:
            return value
        # 1500 posições = 30 s. Margem de 1 s e piso de 2 s, múltiplo de 64.
        frames = int((n_samples / 16000 + 1.0) * 50)
        return min(1500, max(128, -(-frames // 64) * 64))

    def _raw_decode(self, audio: np.ndarray) -> list:
        prompt = self.settings.initial_prompt or self.settings.hotwords or None
        kwargs = {"language": self.settings.language, "beam_size": self.settings.beam_size,
                  "n_threads": self.threads, "audio_ctx": self._audio_ctx(audio.size), "initial_prompt": prompt,
                  "temperature": 0.0, "temperature_inc": 0.0, "no_speech_thold": 0.6}
        try:
            return self.model.transcribe(audio, **kwargs)
        except self._error_type as exc:
            if self.device == "cpu":
                raise
            # Erro de inferência na GPU (driver, VRAM, dispositivo perdido):
            # recarrega na CPU e refaz este mesmo trecho.
            self._fall_back(f"erro durante a transcrição na GPU: {exc}")
            self.model.close()
            self.model = self._model_cls(self.path, use_gpu=False, flash_attn=self.settings.flash_attn)
            self.device = "cpu"
            return self.model.transcribe(audio, **kwargs)


def create_transcriber(model_name: str, settings: SttSettings, allow_download: bool = False) -> Transcriber:
    """O motor de reconhecimento (whisper.cpp). allow_download não é usado: os
    modelos ggml são baixados só pelo tools/warmup.py."""
    backend = (settings.backend or "whispercpp").lower()
    if backend != "whispercpp":
        raise ValueError(
            f"stt.backend '{settings.backend}' não existe mais: o faster-whisper foi substituído pelo whisper.cpp. "
            "Use 'backend: whispercpp' (ou apague a linha) no settings.yaml / settings.local.yaml."
        )
    return WhisperCppTranscriber(model_name, settings, allow_download=allow_download)


@dataclass
class SegmentInfo:
    text: str
    avg_logprob: float  # confiança: 0 = perfeito, mais negativo = pior
    no_speech_prob: float  # chance de ser silêncio/ruído
    discard_reason: str  # "" = aproveitado

    @property
    def discarded(self) -> bool:
        return bool(self.discard_reason)


@dataclass
class Transcription:
    text: str  # o que o Jarvix usaria ("" = descartou tudo)
    segments: list[SegmentInfo]
    discard_reason: str  # por que text ficou vazio, se ficou

    @property
    def raw_text(self) -> str:
        """Tudo que o Whisper escreveu, inclusive o descartado."""
        return " ".join(seg.text for seg in self.segments).strip()


_PHANTOM_REASON = "frase-fantasma do Whisper"


def _word_count(segments: list[SegmentInfo]) -> int:
    return sum(len(s.text.split()) for s in segments if not s.discarded)


def is_hallucination(text: str) -> bool:
    """True se o texto (um segmento) for basicamente uma frase-fantasma do Whisper.

    "Obrigado por assistir." ou "Legendas pela comunidade de Amara.org" sim;
    uma frase longa de verdade que só contém "muito obrigado" no meio, não.
    """
    clean = normalize(text)
    if len(clean) < 2:
        return True
    present = [ghost for ghost in _HALLUCINATIONS if ghost in clean]
    return any(len(ghost) >= _PHANTOM_MIN_SHARE * len(clean) for ghost in present)
