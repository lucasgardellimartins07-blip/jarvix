"""Captura do microfone e sons curtos de feedback.

O stream fica aberto o tempo todo e entrega blocos de 32 ms (512 amostras a
16 kHz — o tamanho que o Silero VAD exige). Enquanto o assistente fala, o
microfone é silenciado para ele não escutar a própria voz.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import threading
from collections.abc import Iterator

import numpy as np
import sounddevice as sd

log = logging.getLogger(__name__)


class AudioError(Exception):
    """Falha ao abrir ou ler o microfone."""


# Ordem de preferência quando o microfone é escolhido pelo nome.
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
    spec: int | str | None, sample_rate: int = 16000, channels: int = 1
) -> int | None:
    """Converte o `audio.input_device` do settings.yaml num índice de verdade.

    Aceita um número, um pedaço do nome do microfone, ou None (padrão do
    Windows). O nome é o mais confiável: os índices mudam de posição toda vez
    que você pluga ou desconecta um dispositivo de áudio.

    Um mesmo microfone aparece várias vezes na lista, uma por driver de áudio.
    Entre eles, este método escolhe o primeiro que realmente aceite gravar em
    mono na taxa pedida — em vez de confiar na ordem e falhar só na hora de
    abrir o stream.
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
        if default is not None and _can_capture(default, sample_rate, channels):
            return default
        log.warning("O microfone padrão do Windows não serve a %d Hz; procurando outro.", sample_rate)
        candidates = devices
    else:
        needle = str(spec).strip().lower()
        candidates = [d for d in devices if needle in d[1].lower()]
        if not candidates:
            available = "\n".join(f"  [{i}] {n}  ({a})" for i, n, _, a in devices)
            raise AudioError(
                f"Nenhum microfone com '{spec}' no nome. Disponíveis:\n{available}\n"
                "Ajuste 'audio.input_device' no config/settings.yaml."
            )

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


class Microphone:
    """Stream contínuo do microfone com fila de blocos e mute."""

    def __init__(
        self,
        device: int | str | None = None,
        sample_rate: int = 16000,
        block_size: int = 512,
        max_queued_blocks: int = 250,
        input_channel: int = 0,
        gain: float | str = "auto",
    ) -> None:
        self.device = resolve_input_device(device, sample_rate, input_channel + 1)
        self.sample_rate = sample_rate
        self.block_size = block_size
        # Abre canais suficientes para alcançar o que interessa e lê só ele.
        self.input_channel = max(0, input_channel)
        self.channels = self.input_channel + 1

        self.auto_gain = str(gain).lower() == "auto"
        self._gain = 1.0 if self.auto_gain else max(1.0, float(gain))
        self._envelope = 0.0
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=max_queued_blocks)
        self._muted = threading.Event()
        self._stream: sd.InputStream | None = None
        self._dropped = 0

    # -- ciclo de vida -------------------------------------------------

    def start(self) -> None:
        if self._stream is not None:
            return
        try:
            self._stream = sd.InputStream(
                device=self.device,
                channels=self.channels,
                samplerate=self.sample_rate,
                blocksize=self.block_size,
                dtype="float32",
                callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            name = self.device if self.device is not None else "padrão do Windows"
            raise AudioError(
                f"Não consegui abrir o microfone ({name}): {exc}\n"
                "Rode 'python tools/list_devices.py' e ajuste 'audio.input_device' no settings.yaml."
            ) from exc

        info = sd.query_devices(self.device if self.device is not None else sd.default.device[0])
        log.info("Microfone: %s (%d Hz)", info["name"], self.sample_rate)

    def stop(self) -> None:
        if self._stream is not None:
            with contextlib.suppress(Exception):
                self._stream.stop()
                self._stream.close()
            self._stream = None
        if self._dropped:
            log.warning("%d blocos de áudio descartados (fila cheia).", self._dropped)

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        if status:
            log.debug("Stream de áudio: %s", status)
        if self._muted.is_set():
            return
        try:
            self._queue.put_nowait(self._amplify(indata[:, self.input_channel]))
        except queue.Full:
            self._dropped += 1

    def _amplify(self, block: np.ndarray) -> np.ndarray:
        """Aplica o ganho de entrada, ajustando-o quando há sinal de verdade."""
        if self.auto_gain:
            peak = float(np.max(np.abs(block)))
            self._envelope = max(peak, self._envelope * _ENVELOPE_DECAY)
            if self._envelope > _MIN_PEAK_TO_ADAPT:
                desired = min(_MAX_GAIN, _TARGET_PEAK / self._envelope)
                step = _GAIN_UP if desired > self._gain else _GAIN_DOWN
                self._gain += (desired - self._gain) * step
                self._gain = float(np.clip(self._gain, 1.0, _MAX_GAIN))
        if self._gain <= 1.0:
            return block.copy()
        return np.clip(block * self._gain, -1.0, 1.0).astype(np.float32)

    @property
    def gain(self) -> float:
        return self._gain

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
        para o laço principal conseguir checar timeouts."""
        while self._stream is not None:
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
