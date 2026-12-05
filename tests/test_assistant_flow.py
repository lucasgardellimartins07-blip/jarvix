"""Fluxo do assistente com microfone, TTS e Whisper falsos (sem áudio real).

Confere as mudanças de latência da etapa 2:
  * "Atlas, comando" com o mesmo modelo transcreve UMA vez só;
  * com modelos diferentes, o comando ainda é retranscrito pelo maior;
  * a ação começa enquanto a resposta ainda está sendo falada;
  * wait_reply / reply_before_action / confirmação esperam a fala.
"""

from __future__ import annotations

import contextlib
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvix import assistant as assistant_module  # noqa: E402
from jarvix.config import Command, Settings, load_commands  # noqa: E402

TTS_SECONDS = 0.4


class FakeMic:
    def __init__(self, **_: object) -> None:
        self.muted_now = False

    @contextlib.contextmanager
    def muted(self):  # noqa: ANN201
        self.muted_now = True
        try:
            yield
        finally:
            self.muted_now = False

    @property
    def pending_blocks(self) -> int:
        return 0


class FakeTTS:
    name = "fake"

    def __init__(self) -> None:
        self.log: list[tuple[str, float, float]] = []

    def say(self, text: str) -> None:
        start = time.monotonic()
        time.sleep(TTS_SECONDS)
        self.log.append((text, start, time.monotonic()))


class FakeStt:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    def transcribe(self, audio: np.ndarray) -> str:
        self.calls += 1
        return self.text


def make(commands: list[Command], **behavior: object) -> tuple[assistant_module.Assistant, FakeTTS]:
    settings = Settings()
    settings.speaker.enabled = False
    for key, value in behavior.items():
        setattr(settings.behavior, key, value)
    tts = FakeTTS()
    with mock.patch.object(assistant_module, "Microphone", FakeMic), \
         mock.patch.object(assistant_module.tts, "create", lambda _settings: tts):
        bot = assistant_module.Assistant(settings, commands)
    return bot, tts


def command(cid: str = "abrir_x", **extra: object) -> Command:
    return Command(id=cid, phrases=["abrir o xis"], actions=[{"type": "say", "text": "x"}],
                   reply="Abrindo o xis.", **extra)


class ActionRecorder:
    def __init__(self) -> None:
        self.started: list[float] = []

    def __call__(self, actions):  # noqa: ANN001, ANN204
        self.started.append(time.monotonic())
        return []


AUDIO = np.zeros(16000, dtype=np.float32)


class MusicSelectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.bot, _ = make(load_commands(ROOT / "config" / "commands.yaml"))
        self.bot.speak = mock.Mock()
        self.run_actions = self.enterContext(mock.patch.object(assistant_module, "run_actions", return_value=[]))

    def test_platform_in_request_plays_directly(self) -> None:
        self.bot.simulate("toca Yellow no Spotify")
        self.run_actions.assert_called_once_with([{"type": "spotify", "query": "yellow"}])
        self.bot.speak.assert_not_called()

    def test_asks_then_preserves_song_when_answered_by_voice(self) -> None:
        self.bot.simulate("toca Yellow do Coldplay")
        self.bot.speak.assert_called_once_with("No YouTube ou no Spotify?", wait=True)
        self.run_actions.assert_not_called()

        self.bot.command_stt = FakeStt("No YouTube")
        self.bot._on_utterance(AUDIO)
        self.run_actions.assert_called_once_with([{"type": "browser", "op": "youtube_play", "query": "yellow do coldplay"}])
        self.assertEqual(self.bot.state, assistant_module.State.IDLE)

    def test_asks_for_title_when_no_song_was_named(self) -> None:
        self.bot.simulate("coloca uma música")
        self.bot.simulate("Spotify")
        self.bot.speak.assert_called_with("Qual música você quer ouvir?", wait=True)
        self.run_actions.assert_not_called()

        self.bot.simulate("Yellow")
        self.run_actions.assert_called_once_with([{"type": "spotify", "query": "yellow"}])

    def test_legacy_play_command_accepts_spotify(self) -> None:
        command = Command(
            id="youtube_tocar",
            phrases=["toca {termo}"],
            actions=[{"type": "browser", "op": "youtube_play", "query": "{termo}"}],
        )
        bot, _ = make([command])
        bot.simulate("toca no Spotify Yellow")
        self.run_actions.assert_called_once_with([{"type": "spotify", "query": "yellow"}])


class RetranscriptionTest(unittest.TestCase):
    def test_same_model_transcribes_once(self) -> None:
        bot, _ = make([command()])
        stt = FakeStt("Atlas, abrir o xis")
        bot.wake_stt = bot.command_stt = stt
        recorder = ActionRecorder()
        with mock.patch.object(assistant_module, "run_actions", recorder):
            bot._on_utterance(AUDIO)  # noqa: SLF001
            bot.wait_speech(5)
        self.assertEqual(stt.calls, 1)
        self.assertEqual(len(recorder.started), 1)

    def test_different_model_still_retranscribes(self) -> None:
        bot, _ = make([command()])
        bot.wake_stt = FakeStt("Atlas, abrir o xiz")
        bot.command_stt = FakeStt("Atlas, abrir o xis")
        recorder = ActionRecorder()
        with mock.patch.object(assistant_module, "run_actions", recorder):
            bot._on_utterance(AUDIO)  # noqa: SLF001
            bot.wait_speech(5)
        self.assertEqual((bot.wake_stt.calls, bot.command_stt.calls), (1, 1))
        self.assertEqual(len(recorder.started), 1)

    def test_helper(self) -> None:
        a, b = FakeStt(""), FakeStt("")
        self.assertFalse(assistant_module.needs_retranscription(a, a))
        self.assertTrue(assistant_module.needs_retranscription(a, b))


class ReplyOverlapTest(unittest.TestCase):
    def run_inline(self, cmd: Command, **behavior: object) -> tuple[float, FakeTTS]:
        bot, tts = make([cmd], **behavior)
        bot.wake_stt = bot.command_stt = FakeStt("Atlas, abrir o xis")
        recorder = ActionRecorder()
        with mock.patch.object(assistant_module, "run_actions", recorder):
            bot._on_utterance(AUDIO)  # noqa: SLF001
            self.assertTrue(bot.wait_speech(5))
        return recorder.started[0], tts

    def test_action_starts_while_reply_is_spoken(self) -> None:
        started, tts = self.run_inline(command())
        text, speech_start, speech_end = tts.log[0]
        self.assertEqual(text, "Abrindo o xis.")
        self.assertLess(started, speech_end)

    def test_wait_reply_waits(self) -> None:
        started, tts = self.run_inline(command(wait_reply=True))
        self.assertGreaterEqual(started, tts.log[0][2])

    def test_global_reply_before_action(self) -> None:
        started, tts = self.run_inline(command(), reply_before_action=True)
        self.assertGreaterEqual(started, tts.log[0][2])

    def test_results_are_spoken_after_reply_in_order(self) -> None:
        bot, tts = make([command()])
        bot.wake_stt = bot.command_stt = FakeStt("Atlas, abrir o xis")
        with mock.patch.object(assistant_module, "run_actions", lambda actions: ["São dez horas."]):
            bot._on_utterance(AUDIO)  # noqa: SLF001
            bot.wait_speech(5)
        self.assertEqual([t for t, _, _ in tts.log], ["Abrindo o xis.", "São dez horas."])
        self.assertGreaterEqual(tts.log[1][1], tts.log[0][2])


class ConfirmationAndTwoStepTest(unittest.TestCase):
    def test_confirmation_question_finishes_before_listening(self) -> None:
        cmd = command(confirm="Tem certeza?")
        bot, tts = make([cmd])
        bot.wake_stt = bot.command_stt = FakeStt("Atlas, abrir o xis")
        recorder = ActionRecorder()
        with mock.patch.object(assistant_module, "run_actions", recorder):
            bot._on_utterance(AUDIO)  # noqa: SLF001
            # Ao voltar, a pergunta já terminou e ele está esperando o "sim".
            self.assertEqual(bot.state, assistant_module.State.CONFIRMING)
            self.assertEqual([t for t, _, _ in tts.log], ["Tem certeza?"])
            self.assertEqual(recorder.started, [])
            bot.command_stt = FakeStt("sim")
            bot._on_utterance(AUDIO)  # noqa: SLF001
            bot.wait_speech(5)
        self.assertEqual(len(recorder.started), 1)

    def test_two_step(self) -> None:
        bot, tts = make([command()])
        bot.wake_stt = FakeStt("Atlas.")
        bot.command_stt = FakeStt("abrir o xis")
        recorder = ActionRecorder()
        with mock.patch.object(assistant_module, "run_actions", recorder), \
             mock.patch.object(assistant_module, "beep", lambda: None):
            bot._on_utterance(AUDIO)  # noqa: SLF001
            self.assertEqual(bot.state, assistant_module.State.WAITING_COMMAND)
            self.assertEqual(tts.log[0][0], bot.settings.wake.reply)  # já terminou de falar
            bot._on_utterance(AUDIO)  # noqa: SLF001
            bot.wait_speech(5)
        self.assertEqual(len(recorder.started), 1)
        self.assertEqual(bot.command_stt.calls, 1)

    def test_vad_reset_requested_after_speech(self) -> None:
        bot, _ = make([command()])
        bot.speak("oi")
        self.assertTrue(bot.wait_speech(5))
        deadline = time.monotonic() + 1
        while not bot._vad_reset.is_set() and time.monotonic() < deadline:  # noqa: SLF001
            time.sleep(0.01)
        self.assertTrue(bot._vad_reset.is_set())  # noqa: SLF001

    def test_latency_is_reported_from_speech_end(self) -> None:
        bot, _ = make([command()])
        bot.wake_stt = bot.command_stt = FakeStt("Atlas, abrir o xis")
        events: list[str] = []
        with mock.patch.object(assistant_module, "run_actions", ActionRecorder()), \
             mock.patch.object(assistant_module, "event", lambda kind, text: events.append(text)), \
             mock.patch.object(assistant_module, "LATENCY_LOG", Path(self._tmp()) / "lat.csv"):
            bot._speech_end = time.monotonic() - 0.7  # noqa: SLF001
            bot._vad_wait_s = 0.7  # noqa: SLF001
            bot._on_utterance(AUDIO)  # noqa: SLF001
            bot.wait_speech(5)
        line = next(e for e in events if e.startswith("latência"))
        self.assertIn("inline", line)

    def _tmp(self) -> str:
        import tempfile

        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        return d


if __name__ == "__main__":
    unittest.main()
