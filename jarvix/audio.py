"""Captura do microfone e sons curtos de feedback.

O Jarvix sempre ouve o microfone padrão do Windows, e acompanha a troca: se o
padrão mudar com ele rodando, o stream é reaberto no novo.

O stream fica aberto o tempo todo e entrega blocos de 32 ms (512 amostras a
16 kHz — o tamanho que o Silero VAD exige). Enquanto o assistente fala, o
microfone é silenciado para ele não escutar a própria voz.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import threading
import time
from collections.abc import Iterator

import numpy as np
import sounddevice as sd

log = logging.getLogger(__name__)


class AudioError(Exception):
    """Falha ao abrir ou ler o microfone."""


# De quanto em quanto tempo conferir se o microfone padrão do Windows mudou.
_DEFAULT_CHECK_INTERVAL_S = 2.0


# Ordem de preferência quando uma ferramenta escolhe o microfone pelo nome.
#
# O WASAPI tem latência muito menor (~3 ms contra ~90 ms do MME), mas em modo
# compartilhado ele fica preso na taxa nativa da placa — quase sempre 44.1 ou
# 48 kHz — e recusa os 16 kHz que o Whisper e o VAD exigem. O MME e o
# DirectSound reamostram sozinhos. Como a resposta do Jarvix leva 1 a 2
# segundos de qualquer jeito, 90 ms de latência de captura não fazem diferença
# nenhuma, e o que importa é simplesmente funcionar.
_HOSTAPI_PRIORITY = {
    "MME": 0,
    "Windows DirectSound": 1,
    "Windows WASAPI": 2,
    "Windows WDM-KS": 3,
}


# Ganho automático. Microfone de headset costuma entregar sinal bem abaixo do
# que o VAD e o Whisper esperam, e o "Microphone Boost" que resolveria isso
# está escondido no painel de som antigo do Windows. Corrigir por software
# funciona em qualquer máquina, sem depender de configuração do usuário.
_TARGET_PEAK = 0.5
# Abaixo deste pico o bloco é silêncio/ruído: não deixe o ganho subir por causa
# dele, senão o ruído de fundo vira "fala" para o VAD.
_MIN_PEAK_TO_ADAPT = 0.008
_MAX_GAIN = 30.0
# O ganho segue um ENVELOPE (pico recente com decaimento), não o pico de cada
# bloco. Bloco a bloco, o ganho dispararia nos vales entre sílabas e a sílaba
# seguinte estouraria — o volume "bomba" e a fala distorce. O envelope segura
# o valor da parte mais alta recente, então os vales não puxam o ganho.
# 0.97 por bloco de 32 ms dá cerca de 0,7 s de memória.
_ENVELOPE_DECAY = 0.97
# Reagir rápido nos dois sentidos: subindo, porque a PRIMEIRA frase depois de
# ligar é justamente o "Jarvix"; descendo, para não clipar quando você
# aproxima a boca do microfone.
_GAIN_UP = 0.40
_GAIN_DOWN = 0.50


class AutoGain:
    """Ganho de entrada do microfone, bloco a bloco (o mesmo do assistente).

    Fica separado do Microphone para o benchmark e o tools/capture_check.py
    aplicarem exatamente o mesmo ganho em gravações brutas.
    gain = "auto" adapta; um número fixa o multiplicador (mínimo 1.0).
    """

    def __init__(self, gain: float | str = "auto", max_gain: float = _MAX_GAIN,
                 min_peak: float = _MIN_PEAK_TO_ADAPT) -> None:
        # max_gain e min_peak só mudam no tools/capture_check.py, para comparar
        # alternativas nas gravações reais; o assistente usa os padrões.
        self.auto = str(gain).lower() == "auto"
        self._fixed = 1.0 if self.auto else max(1.0, float(gain))
        self.value = self._fixed
        self._envelope = 0.0
        self.max_gain = float(max_gain)
        self.min_peak = float(min_peak)

    def reset(self) -> None:
        """Esquece o que aprendeu (ex.: trocou de microfone)."""
        self._envelope = 0.0
        self.value = self._fixed

    def process(self, block: np.ndarray) -> np.ndarray:
        """Aplica o ganho, ajustando-o quando há sinal de verdade. Devolve cópia."""
        if self.auto:
            peak = float(np.max(np.abs(block))) if block.size else 0.0
            self._envelope = max(peak, self._envelope * _ENVELOPE_DECAY)
            if self._envelope > self.min_peak:
                desired = min(self.max_gain, _TARGET_PEAK / self._envelope)
                step = _GAIN_UP if desired > self.value else _GAIN_DOWN
                self.value += (desired - self.value) * step
                self.value = float(np.clip(self.value, 1.0, self.max_gain))
        if self.value <= 1.0:
            return np.array(block, dtype=np.float32, copy=True)
        return np.clip(block * self.value, -1.0, 1.0).astype(np.float32)


def normalize_peak(audio: np.ndarray, target: float = 0.7, max_gain: float = 20.0) -> np.ndarray:
    """Leva o pico do trecho para perto de `target`.

    O Whisper e o ECAPA acertam bem mais com o áudio num nível consistente.
    O teto de ganho evita transformar um trecho quase mudo em ruído alto.
    """
    if audio.size == 0:
        return audio
    peak = float(np.max(np.abs(audio)))
    if peak < 1e-5:
        return audio
    gain = min(target / peak, max_gain)
    if 0.95 < gain < 1.05:
        return audio
    return np.clip(audio * gain, -1.0, 1.0).astype(np.float32)


def _can_capture(device: int | None, sample_rate: int, channels: int = 1) -> bool:
    """O dispositivo aceita mesmo gravar nessa taxa e nesse nº de canais?"""
    try:
        sd.check_input_settings(
            device=device, channels=channels, samplerate=sample_rate, dtype="float32"
        )
        return True
    except Exception as exc:  # noqa: BLE001 - a lib levanta vários tipos
        log.debug("Dispositivo %s não serve para %d Hz / %d ch: %s", device, sample_rate, channels, exc)
        return False


def list_input_devices() -> list[tuple[int, str, int, str]]:
    """Retorna (índice, nome, nº de canais, host API) de cada microfone."""
    apis = sd.query_hostapis()
    devices = []
    for index, info in enumerate(sd.query_devices()):
        if info["max_input_channels"] > 0:
            api = apis[info["hostapi"]]["name"]
            devices.append((index, info["name"], info["max_input_channels"], api))
    return devices


def default_input_device() -> int | None:
    try:
        device = sd.default.device[0]
        return None if device is None or device < 0 else int(device)
    except Exception:  # pragma: no cover - depende do host de áudio
        return None


def resolve_input_device(
    spec: int | str | None = None, sample_rate: int = 16000, channels: int = 1
) -> int:
    """Converte a escolha de microfone num índice de verdade.

    None é o padrão do Windows, o único que o assistente usa. Número ou pedaço
    do nome existem para as ferramentas de diagnóstico testarem outro microfone.

    Pelo nome, um mesmo microfone aparece várias vezes na lista, uma por driver
    de áudio. Entre eles, este método escolhe o primeiro que realmente aceite
    gravar na taxa pedida — em vez de falhar só na hora de abrir o stream.
    """
    devices = list_input_devices()
    if not devices:
        raise AudioError("Nenhum microfone encontrado no sistema.")

    if isinstance(spec, str) and spec.strip().isdigit():
        spec = int(spec.strip())

    if isinstance(spec, int):
        if not _can_capture(spec, sample_rate, channels):
            raise AudioError(
                f"O microfone [{spec}] não aceita gravar mono a {sample_rate} Hz.\n"
                "Drivers WASAPI costumam recusar: escolha a versão MME do mesmo "
                "microfone, ou informe o nome dele para o Jarvix decidir sozinho."
            )
        return spec

    if spec is None or spec == "":
        default = default_input_device()
        if default is None:
            raise AudioError(
                "O Windows não tem microfone padrão. Defina um em "
                "Configurações > Som > Entrada."
            )
        # Sem plano B de propósito: ouvir outro microfone em silêncio seria
        # pior do que avisar que o padrão não funciona.
        if not _can_capture(default, sample_rate, channels):
            raise AudioError(
                f"O microfone padrão do Windows não aceita gravar {channels} canal(is) "
                f"a {sample_rate} Hz. Confira 'audio.input_channel' no "
                "config/settings.yaml e o formato do microfone em "
                "Configurações > Som > Entrada > Propriedades do dispositivo."
            )
        return default

    needle = str(spec).strip().lower()
    candidates = [d for d in devices if needle in d[1].lower()]
    if not candidates:
        available = "\n".join(f"  [{i}] {n}  ({a})" for i, n, _, a in devices)
        raise AudioError(f"Nenhum microfone com '{spec}' no nome. Disponíveis:\n{available}")

    for index, name, _, api in sorted(candidates, key=lambda d: _HOSTAPI_PRIORITY.get(d[3], 9)):
        if _can_capture(index, sample_rate, channels):
            log.info("Microfone: [%d] %s (%s)", index, name, api)
            return index

    tried = "\n".join(f"  [{i}] {n}  ({a})" for i, n, _, a in candidates)
    raise AudioError(
        f"Nenhum destes microfones aceita gravar mono a {sample_rate} Hz:\n{tried}\n"
        "Verifique o formato do microfone em Configurações > Som > Entrada > "
        "Propriedades do dispositivo."
    )


def _reload_portaudio() -> None:
    """Faz o PortAudio reler a lista de dispositivos e o padrão do Windows.

    Ele só lê isso ao inicializar, e o sounddevice não tem API pública para
    repetir. Derruba qualquer stream aberto, então só chame com o microfone
    fechado e na thread que também toca o bipe.
    """
    sd.stop()
    sd._terminate()  # noqa: SLF001
    sd._initialize()  # noqa: SLF001


def _create_default_mic_probe():  # noqa: ANN202
    """Sem a sonda o Jarvix ainda funciona, mas só reabre se o stream morrer."""
    try:
        from .win_audio import DefaultMicProbe

        return DefaultMicProbe()
    except Exception as exc:  # noqa: BLE001 - comtypes ausente, COM indisponível...
        log.warning("Não vou perceber trocas do microfone padrão do Windows: %s", exc)
        return None


class Microphone:
    """Stream contínuo do microfone padrão do Windows, com fila de blocos e mute."""

    def __init__(
        self,
        sample_rate: int = 16000,
        block_size: int = 512,
        max_queued_blocks: int = 250,
        input_channel: int = 0,
        gain: float | str = "auto",
        max_gain: float = _MAX_GAIN,
    ) -> None:
        # Só para falhar cedo, antes de carregar os modelos: start() resolve de novo.
        self.device = resolve_input_device(None, sample_rate, input_channel + 1)
        self.sample_rate = sample_rate
        self.block_size = block_size
        # Abre canais suficientes para alcançar o que interessa e lê só ele.
        self.input_channel = max(0, input_channel)
        self.channels = self.input_channel + 1

        self._agc = AutoGain(gain, max_gain=max_gain)
        self.auto_gain = self._agc.auto
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=max_queued_blocks)
        self._muted = threading.Event()
        self._stream: sd.InputStream | None = None
        self._dropped = 0
        self._running = False
        self._probe = None
        self._default_id: str | None = None
        self._next_check = 0.0
        self._reopen_failing = False

    # -- ciclo de vida -------------------------------------------------

    def start(self) -> None:
        """Abre o microfone. Chame na mesma thread que vai consumir blocks()."""
        if self._running:
            return
        self._probe = _create_default_mic_probe()
        self._default_id = self._read_default_id()
        self._next_check = time.monotonic() + _DEFAULT_CHECK_INTERVAL_S
        self._open_stream()
        self._running = True

    def stop(self) -> None:
        self._running = False
        self._close_stream()
        if self._dropped:
            log.warning("%d blocos de áudio descartados (fila cheia).", self._dropped)

    def _open_stream(self) -> None:
        try:
            # O padrão pode ter mudado desde a última leitura do PortAudio.
            _reload_portaudio()
            self.device = resolve_input_device(None, self.sample_rate, self.channels)
            self._stream = sd.InputStream(
                device=self.device,
                channels=self.channels,
                samplerate=self.sample_rate,
                blocksize=self.block_size,
                dtype="float32",
                callback=self._callback,
            )
            self._stream.start()
        except AudioError:
            raise
        except Exception as exc:
            self._close_stream()
            raise AudioError(f"Não consegui abrir o microfone padrão do Windows: {exc}") from exc

        info = sd.query_devices(self.device)
        log.info("Microfone: %s (%d Hz)", info["name"], self.sample_rate)

    def _close_stream(self) -> None:
        if self._stream is not None:
            with contextlib.suppress(Exception):
                self._stream.stop()
                self._stream.close()
            self._stream = None

    def _read_default_id(self) -> str | None:
        return self._probe.current_id() if self._probe else None

    def _follow_system_default(self) -> None:
        """Reabre o stream se o padrão do Windows mudou ou se o stream morreu."""
        now = time.monotonic()
        if now < self._next_check:
            return
        self._next_check = now + _DEFAULT_CHECK_INTERVAL_S

        current = self._read_default_id()
        alive = self._stream is not None and self._stream.active
        if alive and current == self._default_id:
            return

        self._close_stream()
        try:
            self._open_stream()
        except AudioError as exc:
            # Segue tentando: o microfone pode voltar a qualquer momento.
            # Avisa uma vez só para não encher o log a cada 2 segundos.
            if not self._reopen_failing:
                log.warning("Fiquei sem microfone, tentando de novo: %s", exc)
            self._reopen_failing = True
            return

        self._reopen_failing = False
        self._default_id = current
        # O ganho aprendido era do microfone anterior.
        self.drain()
        self._agc.reset()

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        if status:
            log.debug("Stream de áudio: %s", status)
        if self._muted.is_set():
            return
        try:
            self._queue.put_nowait(self._agc.process(indata[:, self.input_channel]))
        except queue.Full:
            self._dropped += 1

    @property
    def gain(self) -> float:
        return self._agc.value

    @property
    def pending_blocks(self) -> int:
        """Blocos capturados que ainda não foram lidos (atraso do laço principal)."""
        return self._queue.qsize()

    @property
    def dropped(self) -> int:
        """Blocos descartados por fila cheia desde o start() (áudio perdido)."""
        return self._dropped

    # -- mute ----------------------------------------------------------

    @contextlib.contextmanager
    def muted(self) -> Iterator[None]:
        """Silencia a entrada (usado enquanto o assistente fala)."""
        self._muted.set()
        try:
            yield
        finally:
            self.drain()
            self._muted.clear()

    def drain(self) -> None:
        """Descarta o áudio acumulado na fila."""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    # -- leitura -------------------------------------------------------

    def blocks(self, timeout: float = 0.2) -> Iterator[np.ndarray | None]:
        """Gera blocos de áudio. Devolve None a cada `timeout` sem áudio novo,
        para o laço principal conseguir checar timeouts.

        A troca de microfone acontece aqui, entre um bloco e outro, porque esta
        é a mesma thread que toca o bipe: assim nada usa o PortAudio no meio da
        reinicialização, e não há troca enquanto o assistente fala.
        """
        while self._running:
            self._follow_system_default()
            try:
                yield self._queue.get(timeout=timeout)
            except queue.Empty:
                yield None


def beep(
    frequency: float = 880.0,
    duration: float = 0.12,
    volume: float = 0.25,
    sample_rate: int = 44100,
) -> None:
    """Bipe curto de confirmação — mais rápido que uma resposta falada."""
    try:
        t = np.linspace(0.0, duration, int(sample_rate * duration), endpoint=False)
        wave = np.sin(2 * np.pi * frequency * t).astype(np.float32)
        # Envelope para não estalar no início/fim.
        fade = max(1, int(sample_rate * 0.01))
        wave[:fade] *= np.linspace(0.0, 1.0, fade)
        wave[-fade:] *= np.linspace(1.0, 0.0, fade)
        sd.play(wave * volume, sample_rate)
        sd.wait()
    except Exception as exc:  # o bipe nunca deve derrubar o assistente
        log.debug("Falha ao tocar o bipe: %s", exc)
