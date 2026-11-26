"""Perfis de desempenho (jarvix/performance.py) com hardware falso."""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvix import hardware, performance  # noqa: E402
from jarvix.config import Settings, apply_profile  # noqa: E402
from jarvix.hardware import CpuInfo, DeviceChoice, HardwareInfo  # noqa: E402


def hw(cores: int = 6, ram_mb: int = 16000) -> HardwareInfo:
    return HardwareInfo(CpuInfo("CPU falsa", cores, cores * 2, []), ram_mb, ram_mb // 2, [], "1.9.6", ["cpu"])


def settings(performance_name: str, **stt: object) -> Settings:
    base = Settings()
    base.profiles = {"ditado": {"audio": {"silence_ms": 1500}, "stt": {"beam_size": 5}}}
    stt.setdefault("device", "auto")
    return dataclasses.replace(base, stt=dataclasses.replace(base.stt, performance=performance_name, **stt))


class ResolveTest(unittest.TestCase):
    def run_with(self, s: Settings, gpu_ok: bool, info: HardwareInfo | None = None):  # noqa: ANN201
        choice = DeviceChoice(gpu_ok, None, 6, "GPU medida mais rápida" if gpu_ok else "nenhuma GPU utilizável")
        with mock.patch.object(hardware, "choose_device", return_value=choice), \
             mock.patch("jarvix.stt_whispercpp.model_path", return_value=ROOT / "README.md"):
            return performance.apply(s, hw=info or hw())

    def test_manual_changes_nothing(self) -> None:
        s = settings("manual")
        out, resolved = performance.apply(s)
        self.assertIs(out, s)
        self.assertIsNone(resolved.tier)

    def test_auto_with_gpu(self) -> None:
        out, resolved = self.run_with(settings("auto"), gpu_ok=True)
        tier = performance.PROFILES["equilibrado"]["gpu"]
        self.assertEqual((resolved.name, resolved.target), ("equilibrado", "gpu"))
        self.assertEqual(out.stt.backend, "whispercpp")
        self.assertEqual(out.stt.wake_model, out.stt.command_model)  # um modelo só para os comandos
        self.assertEqual((out.stt.command_model, out.stt.quant), (tier.comando.model, tier.comando.quant))

    def test_auto_without_gpu_uses_cpu_tier(self) -> None:
        out, resolved = self.run_with(settings("auto"), gpu_ok=False)
        self.assertEqual((resolved.name, resolved.target), ("equilibrado", "cpu"))
        self.assertEqual(out.stt.device, "cpu")

    def test_auto_weak_cpu_goes_economic(self) -> None:
        _, resolved = self.run_with(settings("auto"), gpu_ok=False, info=hw(cores=2, ram_mb=4000))
        self.assertEqual(resolved.name, "economico")

    def test_explicit_profile_is_kept_on_weak_cpu(self) -> None:
        _, resolved = self.run_with(settings("alta_precisao"), gpu_ok=False, info=hw(cores=2))
        self.assertEqual(resolved.name, "alta_precisao")

    def test_dictation_gets_its_own_model(self) -> None:
        out, resolved = self.run_with(settings("auto"), gpu_ok=True)
        dictation = apply_profile(out, "ditado")
        self.assertEqual(dictation.stt.command_model, resolved.tier.ditado.model)
        self.assertEqual(dictation.stt.beam_size, resolved.tier.ditado.beam)
        self.assertEqual(dictation.audio.silence_ms, 1500)  # o resto do perfil ditado continua

    def test_device_cpu_forces_cpu_tier(self) -> None:
        _, resolved = self.run_with(settings("auto", device="cpu"), gpu_ok=True)
        self.assertEqual(resolved.target, "cpu")


if __name__ == "__main__":
    unittest.main()
