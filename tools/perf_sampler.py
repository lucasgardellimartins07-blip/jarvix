"""Uso de CPU e GPU do próprio processo, para o benchmark (só Windows).

CPU: tempo de CPU do processo (GetProcessTimes) dividido pelo tempo de
relógio = média de núcleos ocupados.
GPU: contadores "GPU Engine" do Windows (PDH, os mesmos do Gerenciador de
Tarefas) filtrados pelo PID deste processo, amostrados numa thread. Mostra o
pico e a média da soma dos motores do processo. Se a PDH falhar, fica None.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes


def _process_cpu_seconds() -> float:
    kernel32 = ctypes.windll.kernel32
    creation, exit_, kernel, user = (wintypes.FILETIME() for _ in range(4))
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    ptr = ctypes.POINTER(wintypes.FILETIME)
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, ptr, ptr, ptr, ptr]
    kernel32.GetProcessTimes(kernel32.GetCurrentProcess(), ctypes.byref(creation), ctypes.byref(exit_),
                             ctypes.byref(kernel), ctypes.byref(user))

    def seconds(ft: wintypes.FILETIME) -> float:
        return ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7

    return seconds(kernel) + seconds(user)


class _PdhGpu:
    PDH_FMT_DOUBLE = 0x00000200
    PDH_MORE_DATA = 0x800007D2

    class _Value(ctypes.Structure):
        _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]

    class _Item(ctypes.Structure):
        pass

    def __init__(self) -> None:
        self._Item._fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", self._Value)]
        self.pdh = ctypes.windll.pdh
        self.query = wintypes.HANDLE()
        self.counter = wintypes.HANDLE()
        if self.pdh.PdhOpenQueryW(None, None, ctypes.byref(self.query)):
            raise OSError("PdhOpenQuery falhou")
        path = r"\GPU Engine(*)\Utilization Percentage"
        if self.pdh.PdhAddEnglishCounterW(self.query, path, None, ctypes.byref(self.counter)):
            raise OSError("contador GPU Engine indisponível")
        self.pdh.PdhCollectQueryData(self.query)
        self.prefix = f"pid_{os.getpid()}_"

    def sample(self) -> float:
        """Soma da utilização (%) dos motores de GPU usados por este processo."""
        self.pdh.PdhCollectQueryData(self.query)
        size = wintypes.DWORD(0)
        count = wintypes.DWORD(0)
        self.pdh.PdhGetFormattedCounterArrayW(self.counter, self.PDH_FMT_DOUBLE, ctypes.byref(size),
                                              ctypes.byref(count), None)
        if not size.value:
            return 0.0
        buf = (ctypes.c_byte * size.value)()
        rc = self.pdh.PdhGetFormattedCounterArrayW(self.counter, self.PDH_FMT_DOUBLE, ctypes.byref(size),
                                                   ctypes.byref(count), buf)
        if rc:
            return 0.0
        items = ctypes.cast(buf, ctypes.POINTER(self._Item))
        total = 0.0
        for i in range(count.value):
            name = items[i].szName or ""
            if name.startswith(self.prefix) and items[i].FmtValue.CStatus == 0:
                total += items[i].FmtValue.doubleValue
        return min(total, 100.0 * 8)

    def close(self) -> None:
        self.pdh.PdhCloseQuery(self.query)


class PerfSampler:
    """with PerfSampler() as perf: ...  -> perf.result()"""

    def __init__(self, interval: float = 0.25) -> None:
        self.interval = interval
        self.gpu_samples: list[float] = []
        self._stop = threading.Event()
        self._gpu: _PdhGpu | None = None
        self._thread: threading.Thread | None = None
        self.gpu_error = ""

    def __enter__(self) -> PerfSampler:
        self._wall0 = time.perf_counter()
        self._cpu0 = _process_cpu_seconds()
        try:
            self._gpu = _PdhGpu()
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
        except Exception as exc:  # noqa: BLE001
            self.gpu_error = str(exc)
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.gpu_samples.append(self._gpu.sample())
            except Exception:  # noqa: BLE001
                break

    def __exit__(self, *exc: object) -> None:
        self._wall = time.perf_counter() - self._wall0
        self._cpu = _process_cpu_seconds() - self._cpu0
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self._gpu:
            self._gpu.close()

    def result(self) -> dict:
        gpu = self.gpu_samples
        return {
            "cpu_nucleos_media": round(self._cpu / self._wall, 2) if self._wall else None,
            "cpu_pct_maquina": round(100 * self._cpu / self._wall / (os.cpu_count() or 1), 1) if self._wall else None,
            "gpu_pct_media": round(sum(gpu) / len(gpu), 1) if gpu else None,
            "gpu_pct_pico": round(max(gpu), 1) if gpu else None,
        }


def vram_used_mb() -> dict[str, int]:
    """VRAM ocupada por GPU (total - livre), segundo o ggml. {} sem whisper.cpp."""
    try:
        from jarvix.stt_whispercpp import library

        return {d.description.strip(): (d.mem_total - d.mem_free) // 2**20 for d in library().devices() if d.is_gpu}
    except Exception:  # noqa: BLE001
        return {}
