"""Segurança e estabilidade: confirmação, privacidade do log e recuperação de falhas."""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from jarvix import performance  # noqa: E402
from jarvix.config import BehaviorSettings, Settings  # noqa: E402
from jarvix.hardware import CpuInfo, DeviceChoice, HardwareInfo  # noqa: E402
from jarvix.intents import read_confirmation  # noqa: E402


class ConfirmationTest(unittest.TestCase):
    def test_any_no_wins(self) -> None:
        b = BehaviorSettings()
        for text in ("não pode desligar", "pode não", "sim, não, cancela", "isso não", "não, pode cancelar"):
            with self.subTest(text=text):
                self.assertIs(read_confirmation(text, b), False)

    def test_clear_yes_and_unknown(self) -> None:
        b = BehaviorSettings()
        self.assertIs(read_confirmation("sim, pode desligar", b), True)
        self.assertIs(read_confirmation("confirma", b), True)
        self.assertIsNone(read_confirmation("talvez mais tarde", b))
        self.assertIsNone(read_confirmation("", b))


class IdlePrivacyTest(unittest.TestCase):
    def run_idle(self, log_text: bool) -> list[str]:
        from test_assistant_flow import FakeStt, command, make

        from jarvix import assistant as assistant_module

        bot, _ = make([command()])
        bot.settings.behavior.log_ignored_speech = log_text
        bot.wake_stt = bot.command_stt = FakeStt("meu cartão é 1234 5678")
        events: list[str] = []
        with mock.patch.object(assistant_module, "event", lambda kind, text: events.append(text)):
            bot._on_utterance(np.zeros(16000, np.float32))  # noqa: SLF001
        return events

    def test_ignored_speech_text_is_not_logged_by_default(self) -> None:
        events = self.run_idle(False)
        self.assertTrue(events)
        self.assertFalse(any("1234" in e for e in events), events)

    def test_can_be_enabled_for_calibration(self) -> None:
        self.assertTrue(any("1234" in e for e in self.run_idle(True)))


class FallbackTest(unittest.TestCase):
    def test_cpu_fallback_picks_another_model(self) -> None:
        s = Settings()
        s.stt = dataclasses.replace(s.stt, command_model="large-v3-turbo", quant="q4_0", device="auto")
        with mock.patch("jarvix.stt_whispercpp.model_path", return_value=ROOT / "README.md"):
            fb = performance.cpu_fallback(s)
        self.assertIsNotNone(fb)
        self.assertEqual((fb.stt.command_model, fb.stt.quant, fb.stt.device), ("small", "q8_0", "cpu"))

    def test_low_ram_goes_economic(self) -> None:
        s = Settings()
        s.stt = dataclasses.replace(s.stt, performance="auto", device="auto")
        hw = HardwareInfo(CpuInfo("cpu", 8, 16, []), 16000, 300, [], "1.9.6", ["cpu"])
        with mock.patch("jarvix.hardware.choose_device", return_value=DeviceChoice(False, None, 8, "sem GPU")), \
             mock.patch("jarvix.stt_whispercpp.model_path", return_value=ROOT / "README.md"), \
             mock.patch.object(performance, "_ram_needed_mb", return_value=900):
            resolved = performance.resolve(s, hw=hw)
        self.assertEqual(resolved.name, "economico")
        self.assertIn("RAM", resolved.reason)

    def test_assistant_load_falls_back_when_model_fails(self) -> None:
        from test_assistant_flow import command, make

        from jarvix import assistant as assistant_module
        from jarvix.stt_whispercpp import WhisperCppError

        bot, _ = make([command()])
        calls: list[str] = []

        def fake_create(name, stt):  # noqa: ANN001, ANN202
            calls.append(f"{name}/{stt.quant}/{stt.device}")
            if len(calls) == 1:
                raise WhisperCppError("arquivo corrompido (simulado)")
            return object()

        fb = dataclasses.replace(bot.settings, stt=dataclasses.replace(bot.settings.stt, command_model="small",
                                                                       wake_model="small", quant="q8_0", device="cpu"))
        with mock.patch.object(assistant_module, "create_transcriber", fake_create), \
             mock.patch.object(assistant_module, "SpeechSegmenter", lambda audio: object()), \
             mock.patch.object(performance, "apply", lambda s: (s, None)), \
             mock.patch.object(performance, "cpu_fallback", return_value=fb):
            bot.load()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], "small/q8_0/cpu")
        self.assertEqual(bot.settings.stt.device, "cpu")


if __name__ == "__main__":
    unittest.main()
