"""ascii_fold (biblioteca padrão) no lugar do Unidecode (GPL)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvix.text import normalize  # noqa: E402
from jarvix.textfold import ascii_fold  # noqa: E402
from jarvix.wakeword import normalize_tokens  # noqa: E402


class FoldTest(unittest.TestCase):
    def test_portuguese_letters(self) -> None:
        self.assertEqual(ascii_fold("ação, coração, avó, pôr, pão, é, à, ü, Ç Ã Õ Ê Í"),
                         "acao, coracao, avo, por, pao, e, a, u, C A O E I")

    def test_other_languages(self) -> None:
        self.assertEqual(ascii_fold("Straße Æsir Øresund Łódź"), "Strasse AEsir Oresund Lodz")

    def test_symbols_become_space_and_output_is_ascii(self) -> None:
        out = ascii_fold("23°C — © ok")
        self.assertTrue(out.isascii())
        self.assertEqual(normalize("23°C — © ok"), "23 c ok")

    def test_command_and_wake_normalization_unchanged(self) -> None:
        # Valores conferidos contra o Unidecode antes da troca.
        self.assertEqual(normalize("Previsão do tempo em São Paulo!"), "previsao do tempo em sao paulo")
        self.assertEqual(normalize("Abre o phpMyAdmin, por favor."), "abre o phpmyadmin por favor")
        self.assertEqual(normalize_tokens("Ei, Átlas! Que horas são?"), ["ei", "atlas", "que", "horas", "sao"])
        self.assertEqual(normalize(""), "")


if __name__ == "__main__":
    unittest.main()
