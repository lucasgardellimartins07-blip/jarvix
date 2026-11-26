"""Palavra de ativação configurável (jarvix/wakeword.py + config)."""

from __future__ import annotations

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvix.config import ActivationSettings, Settings, apply_activation, load_settings  # noqa: E402
from jarvix.wakeword import WakeWordDetector, prompt_words  # noqa: E402


def det(**kw: object) -> WakeWordDetector:
    return WakeWordDetector(ActivationSettings(**kw))


class ExactTest(unittest.TestCase):
    def test_inline_and_two_step(self) -> None:
        d = det()
        for text, remainder in (("Atlas, abra o navegador.", "abra o navegador"),
                                ("Atlas, que horas são?", "que horas sao"),
                                ("ATLAS aumente o volume", "aumente o volume"),
                                ("Atlas.", ""), ("Ei, Atlas! Abre o YouTube", "abre o youtube")):
            with self.subTest(text=text):
                match = d.detect(text)
                self.assertIsNotNone(match)
                self.assertEqual(match.remainder, remainder)

    def test_split_by_whisper(self) -> None:
        self.assertEqual(det().detect("At las, abre o spotify").remainder, "abre o spotify")

    def test_similar_words_do_not_activate(self) -> None:
        d = det()
        for text in ("Vamos atrás dele agora.", "O atleta correu muito.", "A tela travou de novo.",
                     "O Atlético ganhou ontem.", "Atlântico é um oceano.", "atlasado", "Jarvix, abre o YouTube"):
            with self.subTest(text=text):
                self.assertIsNone(d.detect(text))

    def test_position_guard(self) -> None:
        d = det()
        self.assertIsNone(d.detect("Comprei um atlas de geografia para a escola"))
        self.assertIsNotNone(det(max_position=-1).detect("Comprei um atlas de geografia para a escola"))
        self.assertIsNotNone(d.detect("Por favor Atlas abre o youtube"))  # cumprimento não conta
        self.assertIsNotNone(d.detect("Bom dia, Atlas, que horas são?"))
        self.assertIsNotNone(d.detect("Então Atlas, abre o youtube"))  # 2ª palavra vale
        self.assertIsNone(d.detect("Eu vi o atlas ontem"))
        for text in ("O Atlas está na estante da sala.", "Um atlas novo chegou", "Meu atlas sumiu"):
            with self.subTest(text=text):
                self.assertIsNone(d.detect(text))

    def test_aliases_optional(self) -> None:
        d = det(aliases=["atlis", "a tlas"])
        self.assertEqual(d.detect("Atlis, abre o zap").remainder, "abre o zap")
        self.assertEqual(d.detect("a tlas, abre o zap").remainder, "abre o zap")
        self.assertIsNone(det().detect("Atlis, abre o zap"))

    def test_case_and_accents(self) -> None:
        self.assertIsNone(det(case_sensitive=True).detect("atlas, abre"))
        self.assertIsNotNone(det(case_sensitive=True).detect("Atlas, abre"))
        self.assertIsNotNone(det(word="Ômega").detect("omega, que horas são"))
        self.assertIsNone(det(word="Ômega", normalize_accents=False).detect("omega, que horas são"))

    def test_multiword_word(self) -> None:
        d = det(word="Dona Clara")
        self.assertEqual(d.detect("Dona Clara, abre o navegador").remainder, "abre o navegador")
        self.assertIsNone(d.detect("Clara, abre o navegador"))

    def test_inline_disabled(self) -> None:
        match = WakeWordDetector(ActivationSettings(), allow_inline_command=False).detect("Atlas, abre")
        self.assertEqual(match.remainder, "")


class FuzzyTest(unittest.TestCase):
    def test_only_when_enabled(self) -> None:
        self.assertIsNone(det().detect("Atlass, abre"))
        self.assertIsNotNone(det(fuzzy_matching=True, fuzzy_threshold=88).detect("Atlass, abre"))

    def test_short_tokens_never_fuzzy(self) -> None:
        self.assertIsNone(det(word="Ana", fuzzy_matching=True, fuzzy_threshold=50).detect("ama, abre"))

    def test_legacy_jarvix_file_reproduces_old_behaviour(self) -> None:
        s = apply_activation(Settings(), ROOT / "bench" / "roteiros" / "ativacao_jarvix.yaml")
        d = WakeWordDetector.from_settings(s)
        for text in ("Jarvix, ativar modo trabalho", "jarvis abre o youtube", "Jervix", "abre o youtube jarvix"):
            with self.subTest(text=text):
                self.assertIsNotNone(d.detect(text))
        self.assertIsNone(d.detect("já avisei ele"))
        self.assertEqual(s.stt.hotwords, "Jarvix")


class ConfigTest(unittest.TestCase):
    def test_defaults(self) -> None:
        s = load_settings()
        self.assertEqual(s.assistant.name, "Jarvix")
        self.assertEqual(s.activation.word, "Atlas")
        self.assertIn("Atlas", s.stt.hotwords or "")
        self.assertNotIn("Jarvix", s.stt.hotwords or "")

    def test_prompt_follows_word_and_can_be_disabled(self) -> None:
        s = dataclasses.replace(Settings(), activation=ActivationSettings(word="Ômega"))
        self.assertEqual(prompt_words(s), "Ômega")
        s.stt.hotwords = "XAMPP"
        self.assertEqual(prompt_words(s), "Ômega XAMPP")
        s.activation.whisper_prompt = False
        self.assertEqual(prompt_words(s), "XAMPP")

    def test_legacy_settings_file_is_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.yaml"
            path.write_text("wake:\n  word: Jarvix\n  variants: [jarvix, jarvis]\n  threshold: 80\n",
                            encoding="utf-8")
            with self.assertLogs("jarvix.config", level="WARNING"):
                s = load_settings(path)
        self.assertEqual(s.activation.word, "Jarvix")
        self.assertEqual(s.activation.aliases, ["jarvis"])
        self.assertTrue(s.activation.fuzzy_matching)


if __name__ == "__main__":
    unittest.main()
