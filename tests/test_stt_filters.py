"""Filtros do Transcriber com um Whisper falso (sem carregar modelo).

  * frase-fantasma descarta só o SEGMENTO dela, não o texto inteiro;
  * trecho longo que volta sem segmento é retentado com silêncio antes
    (só se stt.empty_retry_lead_ms > 0) e, se continuar vazio, gera aviso;
  * trecho curto nunca é retentado.
"""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvix import stt as stt_module  # noqa: E402
from jarvix.config import SttSettings, TtsSettings  # noqa: E402


def seg(text: str, logprob: float = -0.3, no_speech: float = 0.05) -> SimpleNamespace:
    return SimpleNamespace(text=text, avg_logprob=logprob, no_speech_prob=no_speech)


class FakeModel:
    def __init__(self, outputs: list[list[SimpleNamespace]]) -> None:
        self.outputs = list(outputs)
        self.inputs: list[int] = []

    def transcribe(self, audio, **options):  # noqa: ANN001, ANN003, ANN201
        self.inputs.append(len(audio))
        return iter(self.outputs.pop(0) if self.outputs else []), None


class FakeTranscriber(stt_module.Transcriber):
    """Motor falso: os filtros e a retentativa são os da base, iguais para todo motor."""

    backend = "fake"

    def __init__(self, outputs: list[list[SimpleNamespace]], settings: SttSettings) -> None:
        super().__init__("fake", settings)
        self.model = FakeModel(outputs)

    def _raw_decode(self, audio: np.ndarray) -> list:
        segments, _ = self.model.transcribe(audio)
        return list(segments)


def make(outputs: list[list[SimpleNamespace]], **settings: object) -> stt_module.Transcriber:
    return FakeTranscriber(outputs, dataclasses.replace(SttSettings(), **settings))


def audio(seconds: float) -> np.ndarray:
    return (np.random.default_rng(0).standard_normal(int(seconds * 16000)) * 0.1).astype(np.float32)


class PhantomTest(unittest.TestCase):
    def test_phantom_segment_does_not_drop_real_text(self) -> None:
        tr = make([[seg("Hoje acordei cedo e liguei o computador."), seg("Legendas pela comunidade de Amara.org")]])
        result = tr.transcribe_detailed(audio(8))
        self.assertEqual(result.text, "Hoje acordei cedo e liguei o computador.")
        self.assertEqual(result.segments[1].discard_reason, "frase-fantasma do Whisper")

    def test_lonely_phantom_is_dropped(self) -> None:
        result = make([[seg("Obrigado por assistir.")]]).transcribe_detailed(audio(2))
        self.assertEqual(result.text, "")
        self.assertEqual(result.discard_reason, "frase-fantasma do Whisper")

    def test_long_sentence_with_common_words_is_kept(self) -> None:
        text = "Fiquei muito obrigado pela ajuda de todos vocês hoje"
        self.assertEqual(make([[seg(text)]]).transcribe_detailed(audio(3)).text, text)


class EmptyRetryTest(unittest.TestCase):
    def test_long_empty_chunk_is_retried_with_lead_silence(self) -> None:
        tr = make([[], [seg("texto recuperado")]], empty_retry_lead_ms=500, empty_retry_min_s=5.0)
        result = tr.transcribe_detailed(audio(10))
        self.assertEqual(result.text, "texto recuperado")
        self.assertEqual(tr.model.inputs, [160000, 160000 + 8000])

    def test_sparse_long_chunk_is_retried_and_best_kept(self) -> None:
        # Um "é" para 28 s de fala: retenta; fica a versão com mais palavras.
        tr = make([[seg("é")], [seg("um texto bem mais completo de verdade")]],
                  empty_retry_lead_ms=500, empty_retry_min_s=5.0)
        self.assertEqual(tr.transcribe_detailed(audio(28)).text, "um texto bem mais completo de verdade")
        tr = make([[seg("quatro palavras aqui só")], [seg("x")]], empty_retry_lead_ms=500, empty_retry_min_s=5.0)
        self.assertEqual(tr.transcribe_detailed(audio(28)).text, "quatro palavras aqui só")

    def test_normal_density_is_not_retried(self) -> None:
        tr = make([[seg("uma frase com seis palavras normais")]], empty_retry_lead_ms=500, empty_retry_min_s=5.0)
        tr.transcribe_detailed(audio(6))
        self.assertEqual(len(tr.model.inputs), 1)

    def test_retry_off_by_default_but_warns(self) -> None:
        tr = make([[]])
        with self.assertLogs(stt_module.log, level="WARNING") as logs:
            result = tr.transcribe_detailed(audio(10))
        self.assertEqual(result.text, "")
        self.assertEqual(len(tr.model.inputs), 1)
        self.assertIn("sem nenhum texto", logs.output[0])

    def test_short_chunk_is_not_retried(self) -> None:
        tr = make([[]], empty_retry_lead_ms=500, empty_retry_min_s=5.0)
        tr.transcribe_detailed(audio(2))
        self.assertEqual(len(tr.model.inputs), 1)

    def test_no_retry_when_it_would_pass_the_30s_window(self) -> None:
        tr = make([[]], empty_retry_lead_ms=500, empty_retry_min_s=5.0)
        tr.transcribe_detailed(audio(29.8))
        self.assertEqual(len(tr.model.inputs), 1)

    def test_discarded_segments_are_not_retried(self) -> None:
        # Segmento existe mas foi filtrado (silêncio): os filtros valem, sem retentativa.
        tr = make([[seg("ruído", no_speech=0.9)]], empty_retry_lead_ms=500, empty_retry_min_s=5.0)
        self.assertEqual(tr.transcribe_detailed(audio(10)).text, "")
        self.assertEqual(len(tr.model.inputs), 1)


class PiperFallbackTest(unittest.TestCase):
    def test_missing_voice_falls_back_to_sapi(self) -> None:
        from jarvix import tts

        engine = tts.create(dataclasses.replace(TtsSettings(), engine="piper", piper_voice="pt_BR-nao-existe"))
        self.assertEqual(engine.name, "sapi")

    def test_missing_voice_error_explains_how_to_prepare(self) -> None:
        from jarvix.tts.base import TtsError
        from jarvix.tts.piper import PiperTTS

        with self.assertRaises(TtsError) as ctx:
            PiperTTS(dataclasses.replace(TtsSettings(), piper_voice="pt_BR-nao-existe"))
        self.assertIn("warmup.py --piper-voice pt_BR-nao-existe", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
