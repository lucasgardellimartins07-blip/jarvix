"""Escolha CPU x GPU (jarvix/hardware.py) com hardware falso: sem DLL nem GPU."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvix import hardware  # noqa: E402
from jarvix.hardware import CpuInfo, GpuInfo, HardwareInfo  # noqa: E402


def hw(*gpus: GpuInfo, error: str = "") -> HardwareInfo:
    return HardwareInfo(CpuInfo("CPU falsa", 6, 12, ["AVX2"]), 16000, 8000, list(gpus), "1.9.6", ["cpu"], error)


def gpu(desc: str = "AMD Radeon RX 7600", free: int = 7000, backend: str = "vulkan", ordinal: int = 0,
        integrated: bool = False) -> GpuInfo:
    return GpuInfo(ordinal, f"{backend.capitalize()}{ordinal}", desc, backend, integrated, free, 8000)


class ChooseDeviceTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.model = Path(tmp.name) / "ggml-small.bin"
        self.model.write_bytes(b"\0" * (100 * 2**20))  # 100 MB -> precisa de ~535 MB de VRAM

    def choose(self, info: HardwareInfo, calib: dict | None = None, **kwargs: object) -> hardware.DeviceChoice:
        result = calib or {"gpu_s": 0.1, "cpu_s": 1.0, "gpu_vale_a_pena": True}
        with mock.patch.object(hardware, "calibrate", return_value=result):
            return hardware.choose_device(self.model, hw=info, **kwargs)

    def test_cpu_when_configured(self) -> None:
        choice = self.choose(hw(gpu()), device="cpu")
        self.assertFalse(choice.use_gpu)
        self.assertIn("stt.device: cpu", choice.reason)

    def test_no_gpu(self) -> None:
        choice = self.choose(hw())
        self.assertFalse(choice.use_gpu)
        self.assertIn("nenhuma GPU", choice.reason)

    def test_missing_native_library(self) -> None:
        choice = self.choose(hw(error="DLL ausente"))
        self.assertFalse(choice.use_gpu)
        self.assertIn("DLL ausente", choice.reason)

    def test_gpu_when_faster(self) -> None:
        choice = self.choose(hw(gpu()))
        self.assertTrue(choice.use_gpu)
        self.assertIn("mais rápida", choice.reason)

    def test_gpu_slower_than_cpu_is_not_used(self) -> None:
        choice = self.choose(hw(gpu()), {"gpu_s": 1.0, "cpu_s": 1.05, "gpu_vale_a_pena": False})
        self.assertFalse(choice.use_gpu)
        self.assertIn("não compensou", choice.reason)

    def test_gpu_init_error_reported(self) -> None:
        choice = self.choose(hw(gpu()), {"gpu_erro": "a GPU não inicializou", "gpu_vale_a_pena": False})
        self.assertFalse(choice.use_gpu)
        self.assertIn("não inicializou", choice.reason)

    def test_not_enough_vram(self) -> None:
        choice = self.choose(hw(gpu(free=300)))
        self.assertFalse(choice.use_gpu)
        self.assertIn("VRAM insuficiente", choice.reason)

    def test_dedicated_preferred_over_integrated(self) -> None:
        info = hw(gpu("Radeon Graphics", integrated=True, ordinal=0, free=7900),
                  gpu("RX 7600", ordinal=1, free=7000))
        self.assertEqual(self.choose(info).gpu.description, "RX 7600")

    def test_manual_gpu_index_and_backend(self) -> None:
        info = hw(gpu("A", ordinal=0), gpu("B", ordinal=1, backend="cuda"))
        self.assertEqual(self.choose(info, gpu_index=0).gpu.description, "A")
        self.assertEqual(self.choose(info, device="cuda").gpu.description, "B")
        self.assertFalse(self.choose(info, device="vulkan", gpu_index=1).use_gpu)

    def test_explicit_gpu_skips_calibration_veto(self) -> None:
        choice = self.choose(hw(gpu()), {"gpu_s": 1.0, "cpu_s": 0.5, "gpu_vale_a_pena": False}, device="gpu")
        self.assertTrue(choice.use_gpu)

    def test_threads(self) -> None:
        self.assertEqual(self.choose(hw(), device="cpu").threads, 12)  # 6 núcleos / 12 threads
        self.assertEqual(self.choose(hw(), device="cpu", threads=3).threads, 3)


class FeaturesTest(unittest.TestCase):
    def test_parse_system_info(self) -> None:
        info = "WHISPER : COREML = 0 | CPU : SSE3 = 1 | AVX = 1 | AVX2 = 1 | AVX512 = 0 | OPENMP = 1 |"
        self.assertEqual(hardware._features(info), ["SSE3", "AVX", "AVX2", "OPENMP"])  # noqa: SLF001


if __name__ == "__main__":
    unittest.main()
