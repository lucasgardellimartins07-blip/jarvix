"""Ponte ctypes para o whisper.cpp (jarvix/bin/whispercpp/jarvix_whisper.dll).

A DLL é carregada uma vez por processo; cada WhisperCppModel mantém o modelo
na memória (CPU ou GPU) entre transcrições, sem processo externo nem recarga.

Os backends do ggml são DLLs separadas, carregadas em tempo de execução:
ggml-cpu-*.dll (uma por geração de CPU; o ggml escolhe a melhor) e
ggml-vulkan.dll (só funciona se houver driver Vulkan). Se a do Vulkan não
abrir, sobra a CPU — nenhum erro de GPU impede o reconhecimento.

Nada aqui acessa a rede: o modelo é sempre um arquivo em models/whispercpp/.
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import MODELS_DIR, ROOT

log = logging.getLogger(__name__)

# JARVIX_WHISPERCPP_BIN troca a pasta (testes: simular PC sem Vulkan ou CPU antiga).
BIN_DIR = Path(os.environ.get("JARVIX_WHISPERCPP_BIN") or ROOT / "jarvix" / "bin" / "whispercpp")
WHISPERCPP_MODELS_DIR = MODELS_DIR / "whispercpp"

_API_VERSION = 1

# ggml_backend_dev_type
DEV_CPU, DEV_GPU, DEV_IGPU, DEV_ACCEL = 0, 1, 2, 3


class WhisperCppError(RuntimeError):
    """Biblioteca nativa ausente/incompatível ou falha do whisper.cpp."""


class _JwParams(ctypes.Structure):
    # Mantenha igual a struct jw_params em native/whisper/jarvix_whisper.cpp.
    _fields_ = [
        ("version", ctypes.c_int32),
        ("n_threads", ctypes.c_int32),
        ("beam_size", ctypes.c_int32),
        ("audio_ctx", ctypes.c_int32),
        ("language", ctypes.c_char_p),
        ("initial_prompt", ctypes.c_char_p),
        ("temperature", ctypes.c_float),
        ("temperature_inc", ctypes.c_float),
        ("no_speech_thold", ctypes.c_float),
        ("logprob_thold", ctypes.c_float),
        ("entropy_thold", ctypes.c_float),
        ("no_context", ctypes.c_int32),
        ("suppress_blank", ctypes.c_int32),
        ("suppress_nst", ctypes.c_int32),
    ]


@dataclass
class Device:
    index: int  # posição na lista do ggml
    name: str  # ex.: "Vulkan0", "CPU"
    description: str  # ex.: "AMD Radeon RX 7600"
    type: int  # DEV_CPU / DEV_GPU / DEV_IGPU / DEV_ACCEL
    mem_free: int
    mem_total: int

    @property
    def is_gpu(self) -> bool:
        return self.type in (DEV_GPU, DEV_IGPU)

    @property
    def backend(self) -> str:
        """vulkan | cuda | cpu | outro (pelo nome do dispositivo no ggml)."""
        name = self.name.lower()
        for known in ("vulkan", "cuda", "cpu"):
            if name.startswith(known):
                return known
        return name.rstrip("0123456789") or "outro"


@dataclass
class RawSegment:
    text: str
    avg_logprob: float
    no_speech_prob: float


class _Library:
    """A DLL carregada (singleton por processo)."""

    _instance: _Library | None = None
    _lock = threading.Lock()

    @classmethod
    def get(cls, bin_dir: Path = BIN_DIR) -> _Library:
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(bin_dir)
            return cls._instance

    def __init__(self, bin_dir: Path) -> None:
        dll = bin_dir / "jarvix_whisper.dll"
        if not dll.exists():
            raise WhisperCppError(
                f"Biblioteca do whisper.cpp não encontrada em {bin_dir}. Ela vem pronta no pacote do "
                "Jarvix; no ambiente de desenvolvimento, gere com native\\build_whisper.ps1."
            )
        self.bin_dir = bin_dir
        if hasattr(os, "add_dll_directory"):
            self._dll_dir = os.add_dll_directory(str(bin_dir))
        try:
            lib = ctypes.CDLL(str(dll))
        except OSError as exc:
            raise WhisperCppError(f"Não consegui abrir {dll}: {exc}") from exc
        self._bind(lib)
        if lib.jw_api_version() != _API_VERSION:
            raise WhisperCppError(f"jarvix_whisper.dll incompatível (API {lib.jw_api_version()}, esperado "
                                  f"{_API_VERSION}). Recompile com native\\build_whisper.ps1.")
        self.lib = lib
        lib.jw_log_setup(0)
        # Uma DLL de backend que não abre (sem driver Vulkan, CPU antiga) é ignorada.
        lib.jw_load_backends(str(bin_dir).encode("utf-8"))
        self.version = lib.jw_whisper_version().decode()
        self.system_info = lib.jw_system_info().decode()
        startup = self.take_log()
        log.debug("whisper.cpp %s | %s\n%s", self.version, self.system_info, startup)

    @staticmethod
    def _bind(lib: ctypes.CDLL) -> None:
        c = ctypes
        sig = {
            "jw_api_version": ([], c.c_int),
            "jw_whisper_version": ([], c.c_char_p),
            "jw_system_info": ([], c.c_char_p),
            "jw_log_setup": ([c.c_int], None),
            "jw_log_take": ([c.c_char_p, c.c_int], c.c_int),
            "jw_load_backends": ([c.c_char_p], None),
            "jw_device_count": ([], c.c_int),
            "jw_device_info": ([c.c_int, c.c_char_p, c.c_int, c.c_char_p, c.c_int, c.POINTER(c.c_int),
                                c.POINTER(c.c_uint64), c.POINTER(c.c_uint64)], c.c_int),
            "jw_init": ([c.c_char_p, c.c_int, c.c_int, c.c_int], c.c_void_p),
            "jw_uses_gpu": ([c.c_void_p], c.c_int),
            "jw_free": ([c.c_void_p], None),
            "jw_full": ([c.c_void_p, c.POINTER(c.c_float), c.c_int, c.POINTER(_JwParams)], c.c_int),
            "jw_n_segments": ([c.c_void_p], c.c_int),
            "jw_segment_text": ([c.c_void_p, c.c_int], c.c_char_p),
            "jw_segment_no_speech": ([c.c_void_p, c.c_int], c.c_float),
            "jw_segment_avg_logprob": ([c.c_void_p, c.c_int], c.c_float),
        }
        for name, (args, res) in sig.items():
            fn = getattr(lib, name)
            fn.argtypes = args
            fn.restype = res

    def take_log(self) -> str:
        size = 1 << 16
        buf = ctypes.create_string_buffer(size)
        self.lib.jw_log_take(buf, size)
        return buf.value.decode("utf-8", errors="replace")

    def devices(self) -> list[Device]:
        out = []
        for i in range(self.lib.jw_device_count()):
            name = ctypes.create_string_buffer(256)
            desc = ctypes.create_string_buffer(512)
            kind = ctypes.c_int(0)
            free = ctypes.c_uint64(0)
            total = ctypes.c_uint64(0)
            if self.lib.jw_device_info(i, name, 256, desc, 512, ctypes.byref(kind), ctypes.byref(free),
                                       ctypes.byref(total)) == 0:
                out.append(Device(i, name.value.decode(errors="replace"), desc.value.decode(errors="replace"),
                                  kind.value, free.value, total.value))
        return out


def library() -> _Library:
    return _Library.get()


def model_path(name: str, quant: str = "", folder: Path = WHISPERCPP_MODELS_DIR) -> Path:
    """'small' + 'q8_0' -> models/whispercpp/ggml-small-q8_0.bin."""
    suffix = f"-{quant}" if quant and quant not in ("f16", "none") else ""
    return folder / f"ggml-{name}{suffix}.bin"


class WhisperCppModel:
    """Um modelo ggml carregado (fica na memória até close())."""

    def __init__(self, path: Path, use_gpu: bool, gpu_device: int = 0, flash_attn: bool = True) -> None:
        self._lib = library()
        if not path.exists():
            raise WhisperCppError(f"Modelo whisper.cpp não encontrado: {path}")
        handle = self._lib.lib.jw_init(str(path).encode("utf-8"), int(use_gpu), int(gpu_device), int(flash_attn))
        self.init_log = self._lib.take_log()
        if not handle:
            raise WhisperCppError(f"whisper.cpp não carregou {path.name}:\n{_tail(self.init_log)}")
        self._handle = handle
        self.path = path
        self.on_gpu = bool(self._lib.lib.jw_uses_gpu(handle))
        self._lock = threading.Lock()

    def transcribe(self, audio: np.ndarray, *, language: str = "pt", beam_size: int = 1, n_threads: int = 4,
                   audio_ctx: int = 0, initial_prompt: str | None = None, temperature: float = 0.0,
                   temperature_inc: float = 0.0, no_speech_thold: float = 0.6, logprob_thold: float = -1.0,
                   entropy_thold: float = 2.4) -> list[RawSegment]:
        samples = np.ascontiguousarray(audio, dtype=np.float32)
        params = _JwParams(
            version=_API_VERSION, n_threads=n_threads, beam_size=beam_size, audio_ctx=audio_ctx,
            language=language.encode(), initial_prompt=(initial_prompt or "").encode("utf-8"),
            temperature=temperature, temperature_inc=temperature_inc, no_speech_thold=no_speech_thold,
            logprob_thold=logprob_thold, entropy_thold=entropy_thold, no_context=1, suppress_blank=1,
            suppress_nst=1,
        )
        with self._lock:
            if self._handle is None:
                raise WhisperCppError("modelo já foi liberado")
            ptr = samples.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
            rc = self._lib.lib.jw_full(self._handle, ptr, int(samples.size), ctypes.byref(params))
            run_log = self._lib.take_log()
            if rc != 0:
                raise WhisperCppError(f"whisper_full falhou (código {rc}):\n{_tail(run_log)}")
            lib = self._lib.lib
            return [RawSegment(
                (lib.jw_segment_text(self._handle, i) or b"").decode("utf-8", errors="replace"),
                float(lib.jw_segment_avg_logprob(self._handle, i)),
                float(lib.jw_segment_no_speech(self._handle, i)),
            ) for i in range(lib.jw_n_segments(self._handle))]

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                self._lib.lib.jw_free(self._handle)
                self._handle = None

    def __del__(self) -> None:  # pragma: no cover - limpeza best-effort
        try:
            self.close()
        except Exception:  # noqa: BLE001, S110
            pass


def _tail(text: str, lines: int = 12) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])
