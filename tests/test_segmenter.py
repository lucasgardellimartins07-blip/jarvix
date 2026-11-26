"""Testes do SpeechSegmenter (jarvix/vad.py) com um VAD falso determinístico.

Cada bloco carrega o próprio número nas amostras, então dá para conferir
exatamente que nada foi perdido nem repetido nas fronteiras.

    .venv\\Scripts\\python -m unittest discover -s tests -v
"""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.config import AudioSettings  # noqa: E402
from jarvix.vad import SpeechSegmenter  # noqa: E402

BLOCK = 512


class _Prob:
    def __init__(self, value: float) -> None:
        self.value = value

    def item(self) -> float:
        return self.value


class FakeVad:
    """Probabilidade de voz = amostra [1] do bloco (o [0] guarda o índice)."""

    def __init__(self) -> None:
        self.resets = 0

    def __call__(self, tensor, sample_rate):  # noqa: ANN001
        return _Prob(float(tensor[1]))

    def reset_states(self) -> None:
        self.resets += 1


def make_stream(pattern: list[float]) -> list[np.ndarray]:
    """Um bloco por item: amostra 0 = índice do bloco, amostra 1 = prob de voz."""
    blocks = []
    for index, prob in enumerate(pattern):
        block = np.zeros(BLOCK, dtype=np.float32)
        block[0] = index
        block[1] = prob
        blocks.append(block)
    return blocks


def run(settings: AudioSettings, pattern: list[float], vad: FakeVad | None = None):
    segmenter = SpeechSegmenter(settings, model=vad or FakeVad())
    segments, cuts = [], []
    for block in make_stream(pattern):
        out = segmenter.push(block)
        if out is not None:
            segments.append(out)
            cuts.append(segmenter.last_cut)
    out = segmenter.flush()
    if out is not None:
        segments.append(out)
        cuts.append(segmenter.last_cut)
    return segments, cuts


def ids(segment: np.ndarray) -> list[int]:
    return [int(segment[i]) for i in range(0, len(segment), BLOCK)]


# 32 ms por bloco: silêncio de 1500 ms = 47 blocos; 30 s = 938 blocos.
DICTATION = dataclasses.replace(
    AudioSettings(), silence_ms=1500, max_speech_ms=30000, pre_roll_ms=320, min_speech_ms=300,
)


class LegacyBehaviourTest(unittest.TestCase):
    """cut_search_ms = 0 tem de continuar fazendo exatamente o que fazia."""

    def test_hard_cut_at_max(self) -> None:
        pattern = [0.0] * 5 + [1.0] * 1200 + [0.0] * 60
        segments, cuts = run(DICTATION, pattern)
        self.assertEqual(len(ids(segments[0])), 938)
        self.assertTrue(cuts[0].forced)
        # A fronteira cai no meio da fala.
        self.assertEqual(pattern[ids(segments[0])[-1]], 1.0)
        self.assertEqual(pattern[ids(segments[1])[0]], 1.0)

    def test_no_samples_lost_even_in_legacy(self) -> None:
        pattern = [0.0] * 5 + [1.0] * 1200 + [0.0] * 60
        segments, _ = run(DICTATION, pattern)
        joined = [i for seg in segments for i in ids(seg)]
        self.assertEqual(joined, list(range(joined[0], joined[-1] + 1)))


class PauseCutTest(unittest.TestCase):
    settings = dataclasses.replace(DICTATION, cut_search_ms=3000)

    def assert_contiguous(self, segments: list[np.ndarray]) -> list[int]:
        joined = [i for seg in segments for i in ids(seg)]
        self.assertEqual(joined, list(range(joined[0], joined[-1] + 1)), "perdeu ou repetiu blocos")
        return joined

    def test_cuts_in_the_pause(self) -> None:
        # Fala, pausa curta (10 blocos = 320 ms, abaixo do silêncio que fecha a
        # frase) por volta dos 28 s, e mais fala passando do limite.
        pattern = [0.0] * 3 + [1.0] * 870 + [0.0] * 10 + [1.0] * 300 + [0.0] * 60
        segments, cuts = run(self.settings, pattern)
        self.assert_contiguous(segments)
        first = ids(segments[0])
        self.assertLess(len(first), 938)
        self.assertTrue(cuts[0].forced)
        self.assertFalse(cuts[0].in_speech)
        # O último bloco do 1º trecho e o 1º do 2º estão dentro da pausa.
        self.assertEqual(pattern[first[-1]], 0.0)
        self.assertEqual(pattern[ids(segments[1])[0]], 0.0)

    def test_continuous_speech_still_contiguous(self) -> None:
        pattern = [0.0] * 3 + [0.9] * 1500 + [0.0] * 60
        pattern[900] = 0.6  # ponto "menos falado" da janela
        segments, cuts = run(self.settings, pattern)
        self.assert_contiguous(segments)
        self.assertTrue(cuts[0].in_speech)
        self.assertEqual(ids(segments[0])[-1], 900)

    def test_vad_state_kept_on_forced_cut(self) -> None:
        vad = FakeVad()
        pattern = [0.0] * 3 + [1.0] * 870 + [0.0] * 10 + [1.0] * 300
        segmenter = SpeechSegmenter(self.settings, model=vad)
        emitted = 0
        for block in make_stream(pattern):
            if segmenter.push(block) is not None:
                emitted += 1
        self.assertEqual(emitted, 1)
        self.assertEqual(vad.resets, 0, "o corte forçado não deve zerar o VAD (áudio contínuo)")

    def test_long_dictation_many_cuts(self) -> None:
        rng = np.random.default_rng(7)
        pattern = [0.0] * 3
        while len(pattern) < 4000:
            pattern += [1.0] * int(rng.integers(40, 80)) + [0.0] * int(rng.integers(3, 12))
        pattern += [0.0] * 60
        segments, cuts = run(self.settings, pattern)
        joined = self.assert_contiguous(segments)
        self.assertGreaterEqual(len(segments), 4)
        for seg in segments:
            self.assertLessEqual(len(ids(seg)), 938)
        last_speech = max(i for i, prob in enumerate(pattern) if prob >= 0.5)
        self.assertEqual(joined[-1], last_speech + 47)  # termina no 47º bloco de silêncio
        self.assertFalse(any(c.in_speech for c in cuts if c.forced))


class SilenceTest(unittest.TestCase):
    def test_silence_emits_nothing(self) -> None:
        for settings in (DICTATION, dataclasses.replace(DICTATION, cut_search_ms=3000), AudioSettings()):
            segments, _ = run(settings, [0.0] * 2000)
            self.assertEqual(segments, [])

    def test_sub_threshold_noise_emits_nothing(self) -> None:
        segments, _ = run(AudioSettings(), [0.3, 0.45, 0.2] * 500)
        self.assertEqual(segments, [])

    def test_short_command_is_kept(self) -> None:
        # "sim" de ~350 ms não pode ser descartado pela duração.
        settings = AudioSettings()
        segments, cuts = run(settings, [0.0] * 20 + [1.0] * 11 + [0.0] * 40)
        self.assertEqual(len(segments), 1)
        self.assertFalse(cuts[0].forced)


if __name__ == "__main__":
    unittest.main()
