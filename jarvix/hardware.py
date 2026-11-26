"""Detecção de hardware e escolha do dispositivo do reconhecimento de voz.

Regra central: a GPU só é usada se (1) o ggml a enxergar por um backend
compatível (Vulkan, ou CUDA se a build tiver), (2) houver VRAM livre para o
modelo e (3) ela for MEDIDA como mais rápida que a CPU para aquele modelo.
Estar presente não basta.

A medição (calibração) roda uma vez por combinação de GPU, modelo e build do
whisper.cpp e fica em models/whispercpp/calibracao.json; nas próximas
inicializações o resultado é só lido. Áudio sintético (o tempo do Whisper não
depende do conteúdo da fala para a comparação CPU x GPU).

Tudo local: nada aqui acessa a rede.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

# Margem de VRAM além do tamanho do arquivo do modelo (buffers do encoder/
# decoder e KV cache). Medido na RX 7600: ver README; conservador de propósito.
_VRAM_OVERHEAD = 1.35
_VRAM_RESERVE_MB = 400
# A GPU precisa ser pelo menos isto mais rápida para valer a pena.
_MIN_GPU_SPEEDUP = 1.15
_CALIBRATION_SECONDS = 4.0
_CALIBRATION_VERSION = 1


@dataclass
class CpuInfo:
    name: str
    physical_cores: int
    logical_threads: int
    features: list[str]


@dataclass
class GpuInfo:
    ordinal: int  # índice entre as GPUs (o gpu_device do whisper.cpp)
    name: str  # dispositivo no ggml, ex.: "Vulkan0"
    description: str  # ex.: "AMD Radeon RX 7600"
    backend: str  # vulkan | cuda | ...
    integrated: bool
    vram_free_mb: int
    vram_total_mb: int


@dataclass
class HardwareInfo:
    cpu: CpuInfo
    ram_total_mb: int
    ram_free_mb: int
    gpus: list[GpuInfo] = field(default_factory=list)
    whisper_cpp: str = ""
    backends_loaded: list[str] = field(default_factory=list)
    error: str = ""  # biblioteca nativa ausente etc.

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DeviceChoice:
    use_gpu: bool
    gpu: GpuInfo | None
    threads: int
    reason: str  # por que essa escolha (vai para o log)


# --------------------------------------------------------------------- CPU/RAM


def _cpu_name() -> str:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except OSError:
        import platform

        return platform.processor() or "desconhecido"


def _physical_cores() -> int:
    """Núcleos físicos (Windows: GetLogicalProcessorInformationEx)."""
    try:
        kernel32 = ctypes.windll.kernel32
        size = ctypes.c_ulong(0)
        kernel32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(size))  # RelationProcessorCore
        buf = ctypes.create_string_buffer(size.value)
        if not kernel32.GetLogicalProcessorInformationEx(0, buf, ctypes.byref(size)):
            raise OSError
        count, offset = 0, 0
        while offset < size.value:
            entry_size = ctypes.c_ulong.from_buffer(buf, offset + 4).value
            count += 1
            offset += entry_size
        return max(1, count)
    except Exception:  # noqa: BLE001 - fora do Windows ou API indisponível
        return max(1, (os.cpu_count() or 2) // 2)


def _memory_mb() -> tuple[int, int]:
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    try:
        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return status.ullTotalPhys // 2**20, status.ullAvailPhys // 2**20
    except Exception:  # noqa: BLE001
        return 0, 0


def _features(system_info: str) -> list[str]:
    """'AVX = 1 | AVX2 = 1 | ...' (do whisper.cpp) -> ['AVX', 'AVX2', ...]."""
    out = []
    for part in system_info.split("|"):
        if "=" in part:
            key, _, value = part.partition("=")
            key = key.split(":")[-1].strip()
            if value.strip() == "1" and key:
                out.append(key)
    return out


# ------------------------------------------------------------------ detecção


def detect() -> HardwareInfo:
    """O que esta máquina tem e o que o whisper.cpp consegue usar nela."""
    total, free = _memory_mb()
    threads = os.cpu_count() or 1
    info = HardwareInfo(CpuInfo(_cpu_name(), _physical_cores(), threads, []), total, free)
    try:
        from .stt_whispercpp import library

        lib = library()
    except Exception as exc:  # noqa: BLE001 - sem biblioteca nativa
        info.error = str(exc)
        return info
    info.whisper_cpp = lib.version
    info.cpu.features = _features(lib.system_info)
    ordinal = 0
    for dev in lib.devices():
        info.backends_loaded.append(dev.backend)
        if dev.is_gpu:
            info.gpus.append(GpuInfo(ordinal, dev.name, dev.description.strip(), dev.backend,
                                     dev.type == 2, dev.mem_free // 2**20, dev.mem_total // 2**20))
            ordinal += 1
    info.backends_loaded = sorted(set(info.backends_loaded))
    return info


# Medido no Ryzen 5 5600GT (6 núcleos / 12 threads), small q8_0, comandos do
# conjunto dev: 4 threads 2,79 s, 6 threads 2,51 s, 12 threads 2,13 s de p50,
# com o texto idêntico. Por isso as threads lógicas (SMT) contam, até 12.
_MAX_AUTO_THREADS = 12


def default_threads(cpu: CpuInfo) -> int:
    """Threads lógicas, até 12 (stt.cpu_threads > 0 fixa outro valor)."""
    return max(1, min(cpu.logical_threads or cpu.physical_cores, _MAX_AUTO_THREADS))


def vram_needed_mb(model_file: Path) -> int:
    size_mb = model_file.stat().st_size / 2**20 if model_file.exists() else 0
    return int(size_mb * _VRAM_OVERHEAD + _VRAM_RESERVE_MB)


# ------------------------------------------------------------- calibração


CACHE_NAME = "calibracao.json"


def _cache_key(gpu: GpuInfo, model_file: Path, build: str, threads: int) -> str:
    stat = model_file.stat()
    return f"v{_CALIBRATION_VERSION}|{gpu.backend}|{gpu.description}|{model_file.name}|{stat.st_size}|{build}|t{threads}"


def _read_cache(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def calibrate(model_file: Path, gpu: GpuInfo, threads: int, cache_dir: Path | None = None,
              force: bool = False) -> dict:
    """Mede CPU x GPU com este modelo (uma vez; depois lê do cache)."""
    from .stt_whispercpp import WhisperCppModel, library

    from .config import CACHE_DIR

    cache_path = (cache_dir or CACHE_DIR / "whispercpp") / CACHE_NAME
    cache = _read_cache(cache_path)
    key = _cache_key(gpu, model_file, library().version, threads)
    if not force and key in cache:
        return cache[key]

    rng = np.random.default_rng(0)
    audio = (rng.standard_normal(int(_CALIBRATION_SECONDS * 16000)) * 0.05).astype(np.float32)
    result: dict = {"medido_em": time.strftime("%Y-%m-%dT%H:%M:%S"), "modelo": model_file.name,
                    "gpu": gpu.description, "backend": gpu.backend, "threads": threads}
    for label, use_gpu in (("gpu", True), ("cpu", False)):
        try:
            started = time.perf_counter()
            model = WhisperCppModel(model_file, use_gpu=use_gpu, gpu_device=gpu.ordinal)
            load_s = time.perf_counter() - started
            if use_gpu and not model.on_gpu:
                result["gpu_erro"] = "a GPU não inicializou (veja o log do whisper.cpp)"
                model.close()
                continue
            # 1ª passada aquece (compila shaders do Vulkan, aloca buffers).
            model.transcribe(audio, n_threads=threads, no_speech_thold=2.0)
            runs = []
            for _ in range(2):
                started = time.perf_counter()
                model.transcribe(audio, n_threads=threads, no_speech_thold=2.0)
                runs.append(time.perf_counter() - started)
            model.close()
            result[f"{label}_carga_s"] = round(load_s, 3)
            result[f"{label}_s"] = round(min(runs), 3)
        except Exception as exc:  # noqa: BLE001 - falha de GPU vira "não use a GPU"
            result[f"{label}_erro"] = f"{type(exc).__name__}: {exc}"[:300]
    gpu_s, cpu_s = result.get("gpu_s"), result.get("cpu_s")
    result["gpu_vale_a_pena"] = bool(gpu_s and cpu_s and cpu_s / gpu_s >= _MIN_GPU_SPEEDUP)
    cache[key] = result
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        log.debug("Não consegui gravar %s: %s", cache_path, exc)
    return result


# ------------------------------------------------------------------ escolha


def choose_device(model_file: Path, device: str = "auto", gpu_index: int = -1, threads: int = 0,
                  hw: HardwareInfo | None = None, calibrate_gpu: bool = True) -> DeviceChoice:
    """Decide CPU ou GPU para este modelo, com o motivo (sempre registrado no log).

    device: auto | cpu | gpu | vulkan | cuda. gpu_index: -1 = escolhe sozinho.
    Com device explícito (gpu/vulkan/cuda) a calibração não veta a GPU, mas a
    falta de GPU ou de VRAM ainda leva à CPU.
    """
    hw = hw or detect()
    n_threads = threads if threads and threads > 0 else default_threads(hw.cpu)
    wanted = (device or "auto").lower()
    if wanted == "cpu":
        return DeviceChoice(False, None, n_threads, "CPU escolhida na configuração (stt.device: cpu)")
    if hw.error:
        return DeviceChoice(False, None, n_threads, f"sem biblioteca nativa: {hw.error}")

    candidates = [g for g in hw.gpus if wanted in ("auto", "gpu") or g.backend == wanted]
    if gpu_index >= 0:
        candidates = [g for g in candidates if g.ordinal == gpu_index]
    if not candidates:
        found = ", ".join(f"{g.description} ({g.backend})" for g in hw.gpus) or "nenhuma"
        return DeviceChoice(False, None, n_threads,
                            f"nenhuma GPU utilizável para stt.device={wanted} (GPUs vistas pelo ggml: {found}; "
                            "sem driver Vulkan atualizado a GPU não aparece)")

    need = vram_needed_mb(model_file)
    # Dedicada antes de integrada; depois a com mais VRAM livre.
    candidates.sort(key=lambda g: (g.integrated, -g.vram_free_mb))
    fitting = [g for g in candidates if g.vram_free_mb >= need or g.vram_total_mb == 0]
    if not fitting:
        best = candidates[0]
        return DeviceChoice(False, None, n_threads,
                            f"VRAM insuficiente em {best.description}: {best.vram_free_mb} MB livres, "
                            f"{model_file.name} precisa de ~{need} MB")
    gpu = fitting[0]
    if wanted == "auto" and calibrate_gpu:
        result = calibrate(model_file, gpu, n_threads)
        if not result.get("gpu_vale_a_pena"):
            detail = result.get("gpu_erro") or (f"GPU {result.get('gpu_s')}s x CPU {result.get('cpu_s')}s "
                                                f"num trecho de {_CALIBRATION_SECONDS:.0f} s")
            return DeviceChoice(False, None, n_threads,
                                f"{gpu.description} não compensou para {model_file.name}: {detail}")
        return DeviceChoice(True, gpu, n_threads,
                            f"{gpu.description} ({gpu.backend}) medida {result['cpu_s'] / result['gpu_s']:.1f}x "
                            f"mais rápida que a CPU para {model_file.name}")
    return DeviceChoice(True, gpu, n_threads, f"{gpu.description} ({gpu.backend}) pedida em stt.device={wanted}")
