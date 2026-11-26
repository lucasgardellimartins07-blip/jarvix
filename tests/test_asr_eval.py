"""Testes da normalização e do WER/CER (jarvix/asr_eval.py).

    .venv\\Scripts\\python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvix.asr_eval import align, cer, describe_errors, normalize_for_wer, number_to_words, wer  # noqa: E402


class NumberToWordsTest(unittest.TestCase):
    def test_basic(self) -> None:
        cases = {
            0: "zero", 7: "sete", 15: "quinze", 23: "vinte e três", 50: "cinquenta",
            100: "cem", 101: "cento e um", 158: "cento e cinquenta e oito",
            200: "duzentos", 999: "novecentos e noventa e nove", 1000: "mil",
            1100: "mil e cem", 1020: "mil e vinte", 1230: "mil duzentos e trinta",
            2026: "dois mil e vinte e seis", 45000: "quarenta e cinco mil",
        }
        for n, words in cases.items():
            with self.subTest(n=n):
                self.assertEqual(number_to_words(n), words)

    def test_out_of_range_keeps_digits(self) -> None:
        self.assertEqual(number_to_words(1_000_000), "1000000")


class NormalizeTest(unittest.TestCase):
    def test_case_and_punctuation(self) -> None:
        self.assertEqual(normalize_for_wer("Hoje, acordei!  Será?"), "hoje acordei será")

    def test_accents_preserved(self) -> None:
        # Homófonos e acentos continuam distintos: são erro de verdade.
        self.assertNotEqual(normalize_for_wer("sessão"), normalize_for_wer("seção"))
        self.assertNotEqual(normalize_for_wer("é"), normalize_for_wer("e"))

    def test_time(self) -> None:
        for text in ("7h15", "7:15", "7 h 15", "sete e quinze", "7 e 15"):
            with self.subTest(text=text):
                self.assertEqual(normalize_for_wer(text), "sete e quinze")
        self.assertEqual(normalize_for_wer("às 7h"), "às sete horas")
        self.assertEqual(normalize_for_wer("às 7.15 da manhã"), "às sete e quinze da manhã")
        # Fora de horário, ponto não vira "e".
        self.assertEqual(normalize_for_wer("versão 7.15"), "versão sete quinze")

    def test_money(self) -> None:
        expected = "quarenta e cinco reais e cinquenta centavos"
        for text in ("45,50 reais", "R$ 45,50", "R$45,50", "quarenta e cinco reais e cinquenta centavos",
                     "45 reais e 50 centavos"):
            with self.subTest(text=text):
                self.assertEqual(normalize_for_wer(text), expected)
        self.assertEqual(normalize_for_wer("R$ 1,00"), "um real")
        self.assertEqual(normalize_for_wer("R$ 1.250,00"), "mil duzentos e cinquenta reais")
        self.assertEqual(normalize_for_wer("1.250 pessoas"), "mil duzentos e cinquenta pessoas")

    def test_decimal_without_currency_is_not_money(self) -> None:
        # Sem "reais" não presumimos dinheiro: o reconhecimento omitiu a palavra.
        self.assertEqual(normalize_for_wer("45,50"), "quarenta e cinco vírgula cinquenta")

    def test_plain_numbers(self) -> None:
        self.assertEqual(normalize_for_wer("23 graus"), "vinte e três graus")
        self.assertEqual(normalize_for_wer("158"), "cento e cinquenta e oito")

    def test_no_word_is_dropped(self) -> None:
        text = "descrição e discrição, comprimento e cumprimento"
        self.assertEqual(len(normalize_for_wer(text).split()), 6)


class AlignTest(unittest.TestCase):
    def test_identity(self) -> None:
        result = wer("a b c", "A, b. C!")
        self.assertEqual(result.errors, 0)
        self.assertEqual(result.rate, 0.0)

    def test_counts(self) -> None:
        result = align("a b c d".split(), "a x c d e".split())
        self.assertEqual((result.substitutions, result.deletions, result.insertions), (1, 0, 1))
        result = align("a b c d".split(), "a c d".split())
        self.assertEqual((result.substitutions, result.deletions, result.insertions), (0, 1, 0))

    def test_empty(self) -> None:
        self.assertEqual(align([], []).rate, 0.0)
        self.assertEqual(align(["a"], []).deletions, 1)
        self.assertEqual(align([], ["a"]).rate, float("inf"))

    def test_cer(self) -> None:
        result = cer("seção", "sessão")
        self.assertEqual(result.errors, 2)  # ç->s, +s (ou equivalente)

    def test_describe(self) -> None:
        result = wer("tudo o que estou", "tudo que estou")
        self.assertEqual(describe_errors(result), ["tudo [o -> ∅] que estou"])


class ReferenceReproductionTest(unittest.TestCase):
    """O relatório mediu 15 erros para a transcrição do Jarvix.

    Ele contou 130 palavras porque juntou cada número num token só ("sete e
    quinze" = 1). Aqui números ficam por extenso, então a referência tem 144
    palavras; o número de erros é o mesmo.
    """

    def test_baseline_matches_report(self) -> None:
        ref = (ROOT / "bench" / "referencia_ditado_01.txt").read_text(encoding="utf-8")
        hyp = (ROOT / "bench" / "hipotese_jarvix_baseline_2026-11-24.txt").read_text(encoding="utf-8")
        result = wer(ref, hyp)
        self.assertEqual(result.ref_count, 144)
        self.assertEqual(result.errors, 15)


if __name__ == "__main__":
    unittest.main()
