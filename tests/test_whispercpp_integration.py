"""Integração com o whisper.cpp de verdade (DLL + modelo ggml + voz SAPI).

Pulado se a biblioteca nativa (jarvix/bin/whispercpp) ou o modelo small
(models/whispercpp/ggml-small.bin) não estiverem presentes. Os testes de GPU
são pulados se o ggml não enxergar nenhuma GPU.
"""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from jarvix.config import ActivationSettings, SttSettings  # noqa: E402

try:
    from jarvix import stt_whispercpp

    LIB = stt_whispercpp.library()
    MODEL = stt_whispercpp.model_path("small")
    AVAILABLE = MODEL.exists()
    GPUS = [d for d in LIB.devices() if d.is_gpu]
except Exception:  # noqa: BLE001
    AVAILABLE, GPUS = False, []

_AUDIO: list[np.ndarray] = []


def phrase_audio() -> np.ndarray:
    if not _AUDIO:
        from selftest import synthesize_wav

        audio = synthesize_wav("Atlas, abre o YouTube")
        if audio is None:
            raise unittest.SkipTest("SAPI não gerou áudio")
        pad = np.zeros(8000, np.float32)
        _AUDIO.append(np.concatenate([pad, audio, pad]).astype(np.float32))
    return _AUDIO[0]


def settings(**kw: object) -> SttSettings:
    return dataclasses.replace(SttSettings(), backend="whispercpp", hotwords="Atlas", **kw)


@unittest.skipUnless(AVAILABLE, "whisper.cpp ou ggml-small.bin ausente")
class WhisperCppTest(unittest.TestCase):
    def check_command(self, transcriber) -> None:  # noqa: ANN001
        from jarvix.wakeword import WakeWordDetector

        text = transcriber.transcribe(phrase_audio())
        match = WakeWordDetector(ActivationSettings(word="Atlas")).detect(text)
        self.assertIsNotNone(match, text)
        self.assertIn("youtube", match.remainder.lower().replace(" ", ""), text)

    def test_cpu(self) -> None:
        from jarvix.stt import create_transcriber

        tr = create_transcriber("small", settings(device="cpu"))
        self.assertEqual(tr.device, "cpu")
        self.check_command(tr)

    def test_devices_include_cpu(self) -> None:
        self.assertTrue(any(d.backend == "cpu" for d in LIB.devices()))

    def test_missing_model_is_explicit(self) -> None:
        from jarvix.stt import ModelMissingError, create_transcriber

        with self.assertRaises(ModelMissingError) as ctx:
            create_transcriber("small", settings(quant="q2_k"))
        self.assertIn("warmup.py --whispercpp small --quant q2_k", str(ctx.exception))

    def test_impossible_gpu_index_falls_back_to_cpu(self) -> None:
        from jarvix.stt import create_transcriber

        tr = create_transcriber("small", settings(device="gpu", gpu_device=99))
        self.assertEqual(tr.device, "cpu")
        self.assertIn("nenhuma GPU", tr.fallback_reason)

    @unittest.skipUnless(GPUS, "nenhuma GPU visível para o ggml")
    def test_gpu(self) -> None:
        from jarvix.stt import create_transcriber

        tr = create_transcriber("small", settings(device="gpu"))
        self.assertTrue(tr.device.startswith("gpu:"), tr.device)
        self.check_command(tr)

    @unittest.skipUnless(GPUS, "nenhuma GPU visível para o ggml")
    def test_gpu_inference_error_falls_back_to_cpu(self) -> None:
        from jarvix.stt import create_transcriber

        tr = create_transcriber("small", settings(device="gpu"))
        real = tr.model.transcribe

        def broken(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            raise stt_whispercpp.WhisperCppError("dispositivo perdido (simulado)")

        with self.assertLogs("jarvix.stt", level="WARNING") as logs, \
             mock.patch.object(tr.model, "transcribe", broken):
            text = tr.transcribe(phrase_audio())
        self.assertEqual(tr.device, "cpu")
        self.assertIn("erro durante a transcrição na GPU", logs.output[0])
        self.assertTrue(text)
        _ = real


if __name__ == "__main__":
    unittest.main()
