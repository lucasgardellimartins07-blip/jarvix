"""Orquestração: microfone -> VAD -> Whisper -> palavra de ativação -> comando.

Máquina de estados:

    OCIOSO ──(ouviu "Jarvix")──> ESPERANDO_COMANDO ──(entendeu)──> executa
       ^                              │
       └───────(silêncio/timeout)─────┘

Quando o comando tem `confirm:` no YAML, entra em CONFIRMANDO e espera um
"sim" antes de executar.
"""

from __future__ import annotations

import logging
import threading
import time
from enum import Enum, auto

import numpy as np

from . import tts
from .actions import ActionError, run_actions
from .audio import Microphone, beep
from .config import Command, Settings
from .intents import IntentMatcher, read_confirmation
from .speaker import SpeakerVerifier
from .stt import Transcriber
from .vad import SpeechSegmenter
from .wakeword import WakeWordDetector

log = logging.getLogger(__name__)


class State(Enum):
    IDLE = auto()
    WAITING_COMMAND = auto()
    CONFIRMING = auto()


class Assistant:
    def __init__(self, settings: Settings, commands: list[Command]) -> None:
        self.settings = settings
        self.commands = commands

        self.tts = tts.create(settings.tts)
        self.detector = WakeWordDetector(settings.wake)
        self.matcher = IntentMatcher(commands, settings.behavior.intent_threshold)
        self.verifier = SpeakerVerifier(settings.speaker)
        self.mic = Microphone(
            device=settings.audio.input_device,
            sample_rate=settings.audio.sample_rate,
            block_size=settings.audio.block_size,
            input_channel=settings.audio.input_channel,
            gain=settings.audio.gain,
        )

        # Carregados em load() — são lentos e puxam torch para a memória.
        self.segmenter: SpeechSegmenter | None = None
        self.wake_stt: Transcriber | None = None
        self.command_stt: Transcriber | None = None

        self.state = State.IDLE
        self._deadline = 0.0
        self._pending: Command | None = None
        self._paused = threading.Event()
        self._stop = threading.Event()

    # -- carga ---------------------------------------------------------

    def load(self) -> None:
        """Carrega modelos e perfis de voz. Demora — chame antes do run()."""
        started = time.monotonic()
        self.segmenter = SpeechSegmenter(self.settings.audio)
        self.wake_stt = Transcriber(self.settings.stt.wake_model, self.settings.stt)
        if self.settings.stt.command_model == self.settings.stt.wake_model:
            self.command_stt = self.wake_stt
        else:
            self.command_stt = Transcriber(self.settings.stt.command_model, self.settings.stt)

        if self.settings.speaker.enabled:
            count = self.verifier.load_profiles()
            if count == 0:
                log.warning(
                    "Nenhuma voz cadastrada. Rode 'python tools/enroll.py --name <seu-nome>' "
                    "ou desligue a trava com 'speaker.enabled: false'."
                )
        log.info("Tudo pronto em %.1fs.", time.monotonic() - started)

    def reload_commands(self) -> None:
        from .config import load_commands

        self.commands = load_commands()
        self.matcher = IntentMatcher(self.commands, self.settings.behavior.intent_threshold)
        if self.settings.speaker.enabled:
            self.verifier.load_profiles()
        log.info("Comandos recarregados.")

    # -- controle ------------------------------------------------------

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def pause(self) -> None:
        self._paused.set()
        log.info("Escuta pausada.")

    def resume(self) -> None:
        self._paused.clear()
        self._reset_state()
        self.mic.drain()
        if self.segmenter:
            self.segmenter.reset()
        log.info("Escuta retomada.")

    def stop(self) -> None:
        self._stop.set()

    # -- laço principal ------------------------------------------------

    def run(self) -> None:
        if self.segmenter is None:
            raise RuntimeError("Chame load() antes de run().")

        self.mic.start()
        log.info("Jarvix ouvindo. Diga '%s'.", self.settings.wake.word)
        try:
            for block in self.mic.blocks(timeout=0.2):
                if self._stop.is_set():
                    break
                if self.state is not State.IDLE and time.monotonic() > self._deadline:
                    log.info("Sem resposta a tempo, voltando a ficar ocioso.")
                    self._reset_state()
                if block is None or self._paused.is_set():
                    continue
                utterance = self.segmenter.push(block)
                if utterance is not None:
                    self._on_utterance(utterance)
        finally:
            self.mic.stop()
            log.info("Jarvix encerrado.")

    # -- fluxo ---------------------------------------------------------

    def _on_utterance(self, audio: np.ndarray) -> None:
        duration = len(audio) / self.settings.audio.sample_rate
        if self.state is State.IDLE:
            self._on_idle_utterance(audio, duration)
        elif self.state is State.WAITING_COMMAND:
            self._on_command_utterance(audio, duration)
        else:
            self._on_confirmation_utterance(audio, duration)

    def _on_idle_utterance(self, audio: np.ndarray, duration: float) -> None:
        assert self.wake_stt and self.command_stt
        text = self.wake_stt.transcribe(audio)
        if not text:
            return
        log.debug("[ocioso, %.1fs] ouvi: %r", duration, text)

        match = self.detector.detect(text)
        if match is None:
            return

        if match.remainder:
            # Falou tudo junto ("Jarvix, ativar modo trabalho"). O texto veio do
            # modelo pequeno, então vale reprocessar com o modelo bom.
            refined = self.command_stt.transcribe(audio)
            better = self.detector.detect(refined)
            command_text = better.remainder if better and better.remainder else match.remainder
            log.info("Comando na mesma frase: %r", command_text)
            self._handle_command(command_text, audio)
            return

        if self.settings.wake.beep:
            beep()
        self.speak(self.settings.wake.reply)
        self._enter(State.WAITING_COMMAND)

    def _on_command_utterance(self, audio: np.ndarray, duration: float) -> None:
        assert self.command_stt
        text = self.command_stt.transcribe(audio)
        self._reset_state()
        log.debug("[comando, %.1fs] ouvi: %r", duration, text)
        if not text:
            self.speak(self.settings.behavior.unknown_reply)
            return
        self._handle_command(text, audio)

    def _on_confirmation_utterance(self, audio: np.ndarray, duration: float) -> None:
        assert self.command_stt
        text = self.command_stt.transcribe(audio)
        pending = self._pending
        self._reset_state()
        log.debug("[confirmação, %.1fs] ouvi: %r", duration, text)

        answer = read_confirmation(text, self.settings.behavior)
        if answer is True and pending is not None:
            self._execute(pending)
        elif answer is False:
            self.speak("Ok, cancelado.")
        else:
            self.speak("Não entendi. Cancelei por segurança.")

    def _handle_command(self, text: str, audio: np.ndarray | None) -> None:
        intent = self.matcher.match(text)
        if intent is None:
            self.speak(self.settings.behavior.unknown_reply)
            return

        command = intent.command
        if command.require_auth and audio is not None:
            identification = self.verifier.identify(audio)
            if not identification.authorized:
                self.speak(self.settings.speaker.deny_reply)
                return
        elif command.require_auth:
            log.warning("Comando '%s' exige voz autorizada, mas não há áudio (simulação).", command.id)

        if command.confirm:
            self._pending = command
            self.speak(command.confirm)
            self._enter(State.CONFIRMING)
            return

        self._execute(command)

    def _execute(self, command: Command) -> None:
        if command.reply:
            self.speak(command.reply)
        try:
            for text in run_actions(command.actions):
                self.speak(text)
        except ActionError as exc:
            log.error("Comando '%s' falhou: %s", command.id, exc)
            self.speak(f"Não consegui. {exc}")
        except Exception:  # noqa: BLE001 - nada derruba o assistente
            log.exception("Erro inesperado no comando '%s'.", command.id)
            self.speak("Deu erro ao executar esse comando. Veja o log.")

    # -- auxiliares ----------------------------------------------------

    def speak(self, text: str) -> None:
        log.info("Jarvix: %s", text)
        with self.mic.muted():
            self.tts.say(text)
        if self.segmenter:
            self.segmenter.reset()

    def _enter(self, state: State) -> None:
        self.state = state
        self._deadline = time.monotonic() + self.settings.wake.command_timeout_s

    def _reset_state(self) -> None:
        self.state = State.IDLE
        self._pending = None
        self._deadline = 0.0

    # -- teste sem microfone -------------------------------------------

    def simulate(self, text: str) -> None:
        """Executa um comando a partir de texto, sem passar pelo microfone."""
        log.info("Simulando: %r", text)
        self._handle_command(text, audio=None)
