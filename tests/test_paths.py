"""Pastas com acento ("C:\\Users\\João"): VAD e espeak-ng não podem depender do caminho.

Medido no teste de instalação: em "C:\\DEV\\Jarvix Instalação Teste" o Silero
(torch.jit/fopen) não abria e o espeak-ng do Piper ENCERRAVA o processo.
"""

from __future__ import annotations

import sys
import unittest
import warnings
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class VadLoaderTest(unittest.TestCase):
    def test_same_output_as_silero_loader(self) -> None:
        import torch

        from jarvix.vad import load_vad_model

        model = load_vad_model()  # tem de funcionar em qualquer pasta
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from silero_vad import load_silero_vad

            try:
                reference = load_silero_vad()
            except RuntimeError as exc:
                # Exatamente o defeito que o load_vad_model contorna (pasta com acento).
                self.skipTest(f"carregador original não abre nesta pasta: {exc}")
        rng = np.random.default_rng(0)
        for _ in range(20):
            block = torch.from_numpy((rng.standard_normal(512) * 0.1).astype(np.float32))
            with torch.no_grad():
                self.assertEqual(float(reference(block, 16000)), float(model(block, 16000)))


class EspeakPathTest(unittest.TestCase):
    def test_data_dir_is_ascii_and_exists(self) -> None:
        from jarvix.tts.piper import espeak_data_dir

        path = espeak_data_dir()
        self.assertTrue(str(path).isascii(), path)
        self.assertTrue((path / "phontab").exists())

    def test_accented_folder_uses_ascii_alternative(self) -> None:
        import jarvix.tts.piper as piper_module

        fake = Path("C:/Usuários/João/jarvix/.venv/Lib/site-packages/piper/espeak-ng-data")
        with mock.patch("piper.phonemize_espeak.ESPEAK_DATA_DIR", fake), \
             mock.patch.object(piper_module, "_short_path", return_value="C:\\JOAO~1\\ESPEAK~1"), \
             mock.patch.object(Path, "exists", return_value=True):
            self.assertEqual(str(piper_module.espeak_data_dir()), "C:\\JOAO~1\\ESPEAK~1")


if __name__ == "__main__":
    unittest.main()
