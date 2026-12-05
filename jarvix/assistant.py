"""Orquestração: microfone -> VAD -> Whisper -> palavra de ativação -> comando.

Máquina de estados:

    OCIOSO ──(ouviu a palavra de ativação)──> ESPERANDO_COMANDO ──(entendeu)──> executa
       ^                              │
       └───────(silêncio/timeout)─────┘

Quando o comando tem `confirm:` no YAML, entra em CONFIRMANDO e espera um
"sim" antes de executar.

Latência: a resposta falada de um comando ("Abrindo o YouTube.") toca numa
thread própria enquanto a ação já roda; a ação não espera o TTS. Continuam
esperando a fala terminar: a pergunta de confirmação, o "Pois não?" das duas
etapas e os comandos com `wait_reply: true` (ou tudo, com
`behavior.reply_before_action: true`). O tempo do fim da fala até o início
da ação vai para o monitor e para logs/latencia.csv.
"""

from __future__ import annotations

import csv
import logging
import queue
import threading
import time
from dataclasses import replace
from datetime import datetime
from enum import Enum, auto

import numpy as np

from . import tts, weather
from .actions import ActionError, run_actions
from .audio import Microphone, beep
from .config import LOGS_DIR, Command, Settings
from .intents import IntentMatch, IntentMatcher, fill_slots, music_request, music_service, read_confirmation
from .monitor import event, quote
from .speaker import SpeakerVerifier
from .stt import Transcriber, create_transcriber
from .vad import SpeechSegmenter
from .wakeword import WakeWordDetector

log = logging.getLogger(__name__)


# Comando usado quando a fala é só o nome de um site (ver _bare_site).
BARE_SITE_COMMAND = "abrir_site"


LATENCY_LOG = LOGS_DIR / "latencia.csv"


def needs_retranscription(wake_stt: Transcriber | None, command_stt: Transcriber | None) -> bool:
    """O comando dito junto com a palavra de ativação precisa ser transcrito de novo?

    Só se o modelo de comando for outro: com o mesmo modelo e os mesmos
    parâmetros (o mesmo objeto, ver Assistant.load) o resultado seria idêntico
    e custaria uma transcrição inteira a mais (~1,9 s com o small na CPU).
    """
    return command_stt is not None and command_stt is not wake_stt


class _Speaker:
    """Fila de falas tocadas numa thread só, em ordem, com o microfone mudo.

    say(texto, wait=False) volta na hora; wait=True espera aquela fala acabar.
    Quando a fila esvazia, chama on_idle (o assistente zera o VAD na sua
    própria thread, nunca nesta).
    """

    def __init__(self, tts, mic, on_idle) -> None:  # noqa: ANN001
        self._tts = tts
        self._mic = mic
        self._on_idle = on_idle
        self._queue: queue.Queue[tuple[str, threading.Event]] = queue.Queue()
        self._pending = 0
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None

    @property
    def busy(self) -> bool:
        with self._cond:
            return self._pending > 0

    def say(self, text: str, wait: bool) -> None:
        done = threading.Event()
        with self._cond:
            self._pending += 1
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="jarvix-tts", daemon=True)
                self._thread.start()
        self._queue.put((text, done))
        if wait:
            done.wait()

    def wait_idle(self, timeout: float | None = None) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self._pending == 0, timeout)

    def _run(self) -> None:
        try:  # o SAPI (COM) precisa do COM iniciado nesta thread
            import comtypes

            comtypes.CoInitialize()
        except Exception:  # noqa: BLE001, S110 - sem comtypes os outros motores seguem
            pass
        while True:
            text, done = self._queue.get()
            try:
                with self._mic.muted():
                    self._tts.say(text)
            except Exception:  # noqa: BLE001 - falar nunca derruba o assistente
                log.exception("Falha ao falar %r.", text)
            finally:
                done.set()
                with self._cond:
                    self._pending -= 1
                    idle = self._pending == 0
                    self._cond.notify_all()
                if idle:
                    self._on_idle()


class State(Enum):
    IDLE = auto()
    WAITING_COMMAND = auto()
    CONFIRMING = auto()
    WAITING_MUSIC_SERVICE = auto()
    WAITING_MUSIC_TITLE = auto()


class Assistant:
    def __init__(self, settings: Settings, commands: list[Command]) -> None:
        self.settings = settings
        self.commands = commands

        self.tts = tts.create(settings.tts)
        weather.configure(settings.weather.default_city, settings.weather.timeout_s)
        self.detector = WakeWordDetector.from_settings(settings)
        self.matcher = IntentMatcher(commands, settings.behavior.intent_threshold)
        self.verifier = SpeakerVerifier(settings.speaker)
        self.mic = Microphone(
            sample_rate=settings.audio.sample_rate,
            block_size=settings.audio.block_size,
            input_channel=settings.audio.input_channel,
            gain=settings.audio.gain,
            max_gain=settings.audio.max_gain,
        )

        # Carregados em load() — são lentos e puxam torch para a memória.
        self.segmenter: SpeechSegmenter | None = None
        self.wake_stt: Transcriber | None = None
        self.command_stt: Transcriber | None = None

        self.state = State.IDLE
        self._deadline = 0.0
        self._pending: IntentMatch | None = None
        self._pending_music_service: str | None = None
        self._paused = threading.Event()
        self._stop = threading.Event()

        self._vad_reset = threading.Event()
        self._speaker = _Speaker(self.tts, self.mic, self._vad_reset.set)
        # Medição de latência do comando em andamento.
        self._speech_end: float | None = None  # monotonic do fim estimado da fala
        self._vad_wait_s = 0.0
        self._stt_s = 0.0
        self._form = ""

    # -- carga ---------------------------------------------------------

    def load(self) -> None:
        """Carrega modelos e perfis de voz. Demora — chame antes do run()."""
        started = time.monotonic()
        from . import performance

        # Perfil de desempenho (stt.performance): escolhe motor/modelo pelo hardware.
        self.settings, self.performance = performance.apply(self.settings)
        self.segmenter = SpeechSegmenter(self.settings.audio)
        try:
            self._load_transcribers()
        except Exception as exc:  # noqa: BLE001 - modelo corrompido, sem memória, DLL...
            fallback = performance.cpu_fallback(self.settings)
            if fallback is None:
                raise
            log.error("Não consegui carregar o reconhecimento (%s). Tentando o modelo de CPU %s %s.",
                      exc, fallback.stt.command_model, fallback.stt.quant or "f16")
            event("error", f"Reconhecimento caiu para {fallback.stt.command_model} na CPU: {exc}")
            self.settings = fallback
            self._load_transcribers()

        if self.settings.speaker.enabled:
            count = self.verifier.load_profiles()
            if count == 0:
                log.warning(
                    "Nenhuma voz cadastrada. Rode 'python tools/enroll.py --name <seu-nome>' "
                    "ou desligue a trava com 'speaker.enabled: false'."
                )
        log.info("Tudo pronto em %.1fs.", time.monotonic() - started)

    def _load_transcribers(self) -> None:
        self.wake_stt = create_transcriber(self.settings.stt.wake_model, self.settings.stt)
        if self.settings.stt.command_model == self.settings.stt.wake_model:
            self.command_stt = self.wake_stt
        else:
            self.command_stt = create_transcriber(self.settings.stt.command_model, self.settings.stt)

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
        log.info("%s ouvindo. Diga '%s'.", self.settings.assistant.name, self.settings.activation.word)
        block_s = self.settings.audio.block_size / self.settings.audio.sample_rate
        try:
            for block in self.mic.blocks(timeout=0.2):
                if self._stop.is_set():
                    break
                if self._vad_reset.is_set():
                    # Acabou de falar: o VAD recomeça limpo, como antes.
                    self._vad_reset.clear()
                    self.segmenter.reset()
                if self.state is not State.IDLE and time.monotonic() > self._deadline:
                    log.info("Sem resposta a tempo, voltando a ficar ocioso.")
                    event("info", f"Sem resposta a tempo; voltei a esperar o '{self.settings.activation.word}'.")
                    self._reset_state()
                if block is None or self._paused.is_set() or self._speaker.busy:
                    continue
                utterance = self.segmenter.push(block)
                if utterance is not None:
                    # Fim da fala = agora menos o silêncio que o VAD esperou e
                    # os blocos ainda na fila do microfone.
                    cut = self.segmenter.last_cut
                    self._vad_wait_s = (cut.trailing_silence_blocks if cut else 0) * block_s
                    lag = self._vad_wait_s + self.mic.pending_blocks * block_s
                    self._speech_end = time.monotonic() - lag
                    self._stt_s = 0.0
                    self._on_utterance(utterance)
        finally:
            self.mic.stop()
            self._speaker.wait_idle(timeout=15)
            log.info("Jarvix encerrado.")

    # -- fluxo ---------------------------------------------------------

    def _on_utterance(self, audio: np.ndarray) -> None:
        duration = len(audio) / self.settings.audio.sample_rate
        if self.state is State.IDLE:
            self._on_idle_utterance(audio, duration)
        elif self.state is State.WAITING_COMMAND:
            self._on_command_utterance(audio, duration)
        elif self.state is State.CONFIRMING:
            self._on_confirmation_utterance(audio, duration)
        else:
            assert self.command_stt
            started = time.monotonic()
            text = self.command_stt.transcribe(audio)
            self._stt_s += time.monotonic() - started
            self._answer_music(text)

    def _on_idle_utterance(self, audio: np.ndarray, duration: float) -> None:
        assert self.wake_stt and self.command_stt
        started = time.monotonic()
        text = self.wake_stt.transcribe(audio)
        self._stt_s += time.monotonic() - started
        if not text:
            return
        if self.settings.behavior.log_ignored_speech:
            log.debug("[ocioso, %.1fs] ouvi: %r", duration, text)

        match = self.detector.detect(text)
        if match is None:
            if self.settings.behavior.log_ignored_speech:
                event("idle", f"{quote(text)}  (sem '{self.settings.activation.word}', ignorado)")
            else:
                event("idle", f"(fala ignorada: {duration:.1f}s sem '{self.settings.activation.word}')")
            return
        event("wake", f"{quote(text)}  ('{match.matched}', nota {match.score:.0f})")

        if match.remainder:
            # Falou tudo junto ("Jarvix, ativar modo trabalho").
            self._form = "inline"
            command_text = match.remainder
            if needs_retranscription(self.wake_stt, self.command_stt):
                # O texto veio do modelo de ativação; o de comando é outro
                # (maior), então vale reprocessar com ele.
                started = time.monotonic()
                refined = self.command_stt.transcribe(audio)
                self._stt_s += time.monotonic() - started
                better = self.detector.detect(refined)
                command_text = better.remainder if better and better.remainder else match.remainder
                detail = f"retranscrito em {time.monotonic() - started:.1f}s"
            else:
                detail = "mesmo modelo, sem retranscrever"
            log.info("Comando na mesma frase: %r", command_text)
            event("heard", f"{quote(command_text)}  (mesma frase; {duration:.1f}s de fala, {detail})")
            self._handle_command(command_text, audio)
            return

        if self.settings.wake.beep:
            beep()
        # Espera terminar: o microfone fica mudo enquanto ele fala, e o prazo
        # do comando só começa a contar depois do "Pois não?".
        self.speak(self.settings.wake.reply, wait=True)
        self._enter(State.WAITING_COMMAND)
        event("info", f"Esperando o comando ({self.settings.wake.command_timeout_s:.0f}s)...")

    def _on_command_utterance(self, audio: np.ndarray, duration: float) -> None:
        assert self.command_stt
        started = time.monotonic()
        text = self.command_stt.transcribe(audio)
        elapsed = time.monotonic() - started
        self._stt_s += elapsed
        self._form = "duas_etapas"
        self._reset_state()
        log.debug("[comando, %.1fs] ouvi: %r", duration, text)
        event("heard", f"{quote(text) if text else '(nada reconhecido)'}  "
                       f"({duration:.1f}s de fala, transcrito em {elapsed:.1f}s)")
        if not text:
            self.speak(self.settings.behavior.unknown_reply)
            return
        self._handle_command(text, audio)

    def _on_confirmation_utterance(self, audio: np.ndarray, duration: float) -> None:
        assert self.command_stt
        started = time.monotonic()
        text = self.command_stt.transcribe(audio)
        self._stt_s += time.monotonic() - started
        self._form = "confirmacao"
        pending = self._pending
        self._reset_state()
        log.debug("[confirmação, %.1fs] ouvi: %r", duration, text)
        event("heard", f"{quote(text) if text else '(nada reconhecido)'}  (resposta ao 'tem certeza?')")

        answer = read_confirmation(text, self.settings.behavior)
        if answer is True and pending is not None:
            event("info", "Confirmado.")
            self._execute(pending)
        elif answer is False:
            self.speak("Ok, cancelado.")
        else:
            self.speak("Não entendi. Cancelei por segurança.")

    def _handle_command(self, text: str, audio: np.ndarray | None) -> None:
        intent = self.matcher.match(text) or self._bare_site(text)
        if intent is None:
            self.speak(self.settings.behavior.unknown_reply)
            return

        command = intent.command
        if command.require_auth and audio is not None:
            identification = self.verifier.identify(audio)
            if not identification.authorized:
                event("error", f"Voz não autorizada para '{command.id}'.")
                self.speak(self.settings.speaker.deny_reply)
                return
        elif command.require_auth:
            log.warning("Comando '%s' exige voz autorizada, mas não há áudio (simulação).", command.id)

        if command.confirm:
            event("info", "Comando pede confirmação; esperando 'sim' ou 'não'.")
            self._pending = intent
            # A pergunta precisa terminar antes de ouvir o "sim".
            self.speak(str(fill_slots(command.confirm, intent.slots)), wait=True)
            self._enter(State.CONFIRMING)
            return

        self._execute(intent)

    def _answer_music(self, text: str) -> None:
        pending = self._pending
        if pending is None:
            self._reset_state()
            return

        event("heard", f"{quote(text)} (resposta sobre a música)")
        self._form = "musica"
        if text.strip().lower().rstrip(".!?") in {"cancela", "cancelar", "desiste"}:
            self._reset_state()
            self.speak("Ok, cancelado.")
            return

        if self.state is State.WAITING_MUSIC_SERVICE:
            service = music_service(text)
            if service:
                self._reset_state()
                self._execute(pending, service=service)
            else:
                self.speak("Diga YouTube ou Spotify.", wait=True)
                self._enter(State.WAITING_MUSIC_SERVICE)
        elif text.strip():
            service = self._pending_music_service
            self._reset_state()
            self._execute(replace(pending, slots={**pending.slots, "termo": text}), service=service)

    def _execute(self, intent: IntentMatch, *, service: str | None = None) -> None:
        command = intent.command
        # "{alvo}" / "{cidade}" do YAML viram o que foi falado na lacuna.
        actions = fill_slots(command.actions, intent.slots)
        music = music_request(intent)
        if music is not None:
            service = music.service or service
            if service is None or not music.query:
                self._pending = intent
                self._pending_music_service = service
                if service is None:
                    self.speak("No YouTube ou no Spotify?", wait=True)
                    self._enter(State.WAITING_MUSIC_SERVICE)
                else:
                    self.speak("Qual música você quer ouvir?", wait=True)
                    self._enter(State.WAITING_MUSIC_TITLE)
                return
            if service == "spotify":
                actions = [{"type": "spotify", "query": music.query}]
            else:
                actions = [{"type": "browser", "op": "youtube_play", "query": music.query}]
        if command.reply and music is None:
            # Por padrão a ação começa junto com a fala da resposta. Comandos
            # cuja ação depende de a fala ter terminado usam wait_reply: true.
            wait = command.wait_reply or self.settings.behavior.reply_before_action
            self.speak(str(fill_slots(command.reply, intent.slots)), wait=wait)
        self._report_latency(command)
        try:
            for text in run_actions(actions):
                self.speak(text)
        except ActionError as exc:
            log.error("Comando '%s' falhou: %s", command.id, exc)  # aparece no monitor como ERRO
            self.speak(f"Não consegui. {exc}")
        except Exception:  # noqa: BLE001 - nada derruba o assistente
            log.exception("Erro inesperado no comando '%s'.", command.id)
            self.speak("Deu erro ao executar esse comando. Veja o log.")

    def _bare_site(self, text: str) -> IntentMatch | None:
        """Só o nome de um site ("Instagram.") vale como "abrir Instagram".

        Acontece quando o começo da fala se perde e o Whisper escreve apenas o
        nome. Só tenta com até 3 palavras, e só se o nome for mesmo um site
        (lista embutida, apelidos ou buscador); senão segue o "não entendi".
        """
        from . import web
        from .text import FILLERS, tokens

        words = [w for w in tokens(text) if w not in FILLERS]
        command = next((c for c in self.commands if c.id == BARE_SITE_COMMAND), None)
        if command is None or not 1 <= len(words) <= 3:
            return None
        action = next((a for a in command.actions if a.get("type") == "web"), {})
        aliases = {str(k): str(v) for k, v in (action.get("sites") or {}).items()}
        try:
            site = web.find_site(" ".join(words), aliases)
        except web.SiteLookupError:
            return None
        if site.url is None:
            return None
        event("match", f"{command.id}  (só o nome de um site: \"{site.name}\")")
        return IntentMatch(command=command, score=100, phrase="(nome de site)", slots={"alvo": site.name})

    # -- auxiliares ----------------------------------------------------

    def speak(self, text: str, wait: bool = False) -> None:
        """Fala na thread de voz. wait=True só volta quando a fala terminar.

        As falas tocam em ordem (a resposta antes do resultado da ação), com o
        microfone mudo; ao terminar, o VAD é zerado no laço principal.
        """
        log.info("Jarvix: %s", text)
        event("say", quote(text))
        self._speaker.say(text, wait=wait)

    def wait_speech(self, timeout: float | None = None) -> bool:
        """Espera as falas pendentes acabarem (ex.: antes de sair do --simulate)."""
        return self._speaker.wait_idle(timeout)

    def _report_latency(self, command: Command) -> None:
        """Fim da fala -> início da ação, no monitor e em logs/latencia.csv."""
        if self._speech_end is None:
            return  # simulação por texto: não houve fala
        total = time.monotonic() - self._speech_end
        self._speech_end = None
        rest = max(0.0, total - self._vad_wait_s - self._stt_s)
        event("info", f"latência {total:.2f}s até a ação ({self._form or '?'}: VAD {self._vad_wait_s:.2f}s + "
                      f"transcrição {self._stt_s:.2f}s + resto {rest:.2f}s)")
        try:
            LATENCY_LOG.parent.mkdir(parents=True, exist_ok=True)
            new = not LATENCY_LOG.exists()
            with open(LATENCY_LOG, "a", newline="", encoding="utf-8-sig") as fh:
                writer = csv.writer(fh, delimiter=";")
                if new:
                    writer.writerow(["quando", "comando", "forma", "espera_vad_s", "transcricao_s", "total_s",
                                     "silence_ms", "modelo_ativacao", "modelo_comando"])
                writer.writerow([datetime.now().isoformat(timespec="seconds"), command.id, self._form,
                                 round(self._vad_wait_s, 3), round(self._stt_s, 3), round(total, 3),
                                 self.settings.audio.silence_ms, self.settings.stt.wake_model,
                                 self.settings.stt.command_model])
        except OSError as exc:
            log.debug("Não consegui gravar %s: %s", LATENCY_LOG, exc)

    def _enter(self, state: State) -> None:
        self.state = state
        self._deadline = time.monotonic() + self.settings.wake.command_timeout_s

    def _reset_state(self) -> None:
        self.state = State.IDLE
        self._pending = None
        self._pending_music_service = None
        self._deadline = 0.0

    # -- teste sem microfone -------------------------------------------

    def simulate(self, text: str) -> None:
        """Executa um comando a partir de texto, sem passar pelo microfone."""
        log.info("Simulando: %r", text)
        event("heard", f"{quote(text)}  (simulado, sem microfone)")
        self._speech_end = None
        if self.state in (State.WAITING_MUSIC_SERVICE, State.WAITING_MUSIC_TITLE):
            self._answer_music(text)
        else:
            self._handle_command(text, audio=None)
        self.wait_speech(timeout=60)
