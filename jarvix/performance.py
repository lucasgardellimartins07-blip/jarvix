"""Perfis de desempenho do reconhecimento de voz (stt.performance).

  auto           escolhe sozinho conforme o hardware: GPU utilizável (Vulkan/
                 CUDA, com VRAM e medida mais rápida que a CPU) -> perfil
                 equilibrado de GPU; senão, CPU equilibrada ou econômica conforme
                 núcleos e RAM.
  economico      PCs antigos/fracos: modelos menores e quantizados.
  equilibrado    uso diário (recomendado).
  alta_precisao  modelos maiores, sobretudo no ditado.
  manual         usa exatamente stt.* e profiles.* do settings.yaml (rollback).

Cada perfil tem valores para comandos (palavra de ativação + comando: o mesmo
modelo, para não transcrever duas vezes) e para o ditado (perfil "ditado" do
tools/transcribe.py), separados para GPU e CPU. Os números que justificam cada
escolha estão no README (seção "Reconhecimento: whisper.cpp"), medidos no
Ryzen 5 5600GT + RX 7600; em outro hardware o "auto" mede antes de usar a GPU.
"""

from __future__ import annotations

import copy
import dataclasses
import logging
from dataclasses import dataclass

from .config import Settings

log = logging.getLogger(__name__)

NAMES = ("auto", "economico", "equilibrado", "alta_precisao", "manual")


@dataclass(frozen=True)
class Choice:
    model: str
    quant: str  # "" = f16
    beam: int


@dataclass(frozen=True)
class Tier:
    comando: Choice
    ditado: Choice


# CONGELADO em 25/11/2026 com o conjunto dev (gravações reais; ver README,
# "Reconhecimento: whisper.cpp"). Comandos: beam 1 sempre (beam 5 executou mais
# comandos errados nos dois candidatos); audio_ctx 0 (o automático derrubou o
# acerto). Ditado: beam 5 com corte na pausa (perfil "ditado").
PROFILES: dict[str, dict[str, Tier]] = {
    # GPU com pouca VRAM / CPU fraca. Na CPU não há opção medida que seja ao
    # mesmo tempo mais leve e segura: o base q8_0 executou 11 comandos errados
    # em 89; fica o small q5_0 (menos RAM que o q8_0, mesma precisão).
    "economico": {
        "gpu": Tier(Choice("small", "q8_0", 1), Choice("small", "q8_0", 5)),
        "cpu": Tier(Choice("small", "q5_0", 1), Choice("small", "q5_0", 5)),
    },
    # Recomendado. GPU: 82/89 comandos (Jarvix) e 31/31 (Atlas) no dev, 1 e 0
    # comandos errados, p50 ~1,0 s. CPU: 78/89, p50 2,1 s com 12 threads.
    "equilibrado": {
        "gpu": Tier(Choice("large-v3-turbo", "q4_0", 1), Choice("large-v3-turbo", "q4_0", 5)),
        "cpu": Tier(Choice("small", "q8_0", 1), Choice("small", "q8_0", 5)),
    },
    # Ditado mais preciso: turbo f16 (GPU, WER 2,5% no dev) e turbo q5_0 (CPU,
    # 2,5%, mas ~0,56 s por segundo de fala).
    "alta_precisao": {
        "gpu": Tier(Choice("large-v3-turbo", "q4_0", 1), Choice("large-v3-turbo", "", 5)),
        "cpu": Tier(Choice("small", "", 1), Choice("large-v3-turbo", "q5_0", 5)),
    },
}

# Abaixo disto a CPU cai para o econômico no "auto".
_MIN_CORES_BALANCED = 4
_MIN_RAM_MB_BALANCED = 6000


@dataclass
class Resolved:
    name: str  # perfil efetivo (auto vira um dos outros)
    target: str  # gpu | cpu
    tier: Tier | None
    reason: str


def resolve(settings: Settings, hw=None) -> Resolved:  # noqa: ANN001
    """Decide qual perfil e alvo (GPU/CPU) usar. Não altera nada."""
    wanted = (settings.stt.performance or "manual").lower()
    if wanted not in NAMES:
        log.warning("stt.performance '%s' desconhecido; usando 'auto'.", wanted)
        wanted = "auto"
    if wanted == "manual":
        return Resolved("manual", "", None, "stt.performance: manual (valores do settings.yaml)")

    from . import hardware
    from .stt_whispercpp import model_path

    hw = hw or hardware.detect()
    name = "equilibrado" if wanted == "auto" else wanted
    target, why = "cpu", "stt.device: cpu"
    if settings.stt.device != "cpu":
        # No "auto", se o modelo do equilibrado não couber na GPU, tenta o do
        # econômico (GPU com pouca VRAM ainda vale mais que a CPU).
        names = [name, "economico"] if wanted == "auto" else [name]
        for candidate in names:
            probe = PROFILES[candidate]["gpu"].comando
            path = model_path(probe.model, probe.quant)
            if not path.exists():
                why = f"{path.name} não está em models/whispercpp"
                continue
            choice = hardware.choose_device(path, settings.stt.device, settings.stt.gpu_device,
                                            settings.stt.cpu_threads, hw=hw)
            why = choice.reason
            if choice.use_gpu:
                target, name = "gpu", candidate
                break
    if wanted == "auto" and target == "cpu" and (hw.cpu.physical_cores < _MIN_CORES_BALANCED
                                                 or 0 < hw.ram_total_mb < _MIN_RAM_MB_BALANCED):
        name = "economico"
        why += f"; CPU com {hw.cpu.physical_cores} núcleos e {hw.ram_total_mb // 1024} GB -> econômico"
    if target == "cpu" and name != "economico" and 0 < hw.ram_free_mb:
        need = _ram_needed_mb(PROFILES[name]["cpu"].comando.model, PROFILES[name]["cpu"].comando.quant)
        if hw.ram_free_mb < need:
            name = "economico"
            why += f"; só {hw.ram_free_mb} MB de RAM livres (precisa de ~{need} MB) -> econômico"
    return Resolved(name, target, PROFILES[name][target], why)


def cpu_fallback(settings: Settings) -> Settings | None:
    """Settings com o modelo de CPU mais leve disponível (último recurso)."""
    from .stt_whispercpp import model_path

    current = (settings.stt.command_model, settings.stt.quant, settings.stt.device)
    for name in ("equilibrado", "economico"):
        choice = PROFILES[name]["cpu"].comando
        if (choice.model, choice.quant, "cpu") == current or not model_path(choice.model, choice.quant).exists():
            continue
        stt = dataclasses.replace(settings.stt, backend="whispercpp", wake_model=choice.model,
                                  command_model=choice.model, quant=choice.quant, beam_size=choice.beam, device="cpu")
        return dataclasses.replace(settings, stt=stt)
    return None


def _ram_needed_mb(model: str, quant: str) -> int:
    from .stt_whispercpp import model_path

    path = model_path(model, quant)
    size = path.stat().st_size / 2**20 if path.exists() else 0
    return int(size * 1.4 + 400)


def apply(settings: Settings, hw=None) -> tuple[Settings, Resolved]:  # noqa: ANN001
    """Settings com stt (comandos) e profiles.ditado ajustados ao perfil."""
    resolved = resolve(settings, hw)
    if resolved.tier is None:
        return settings, resolved
    cmd, dit = resolved.tier.comando, resolved.tier.ditado
    stt = dataclasses.replace(settings.stt, backend="whispercpp", wake_model=cmd.model, command_model=cmd.model,
                              quant=cmd.quant, beam_size=cmd.beam,
                              device="cpu" if resolved.target == "cpu" else settings.stt.device)
    profiles = copy.deepcopy(settings.profiles)
    ditado = profiles.setdefault("ditado", {}) or {}
    profiles["ditado"] = ditado
    ditado_stt = dict(ditado.get("stt") or {})
    ditado_stt.update({"command_model": dit.model, "quant": dit.quant, "beam_size": dit.beam})
    ditado["stt"] = ditado_stt
    log.info("Perfil de desempenho '%s' (%s): comandos %s %s beam %d | ditado %s %s beam %d — %s",
             resolved.name, resolved.target.upper(), cmd.model, cmd.quant or "f16", cmd.beam,
             dit.model, dit.quant or "f16", dit.beam, resolved.reason)
    return dataclasses.replace(settings, stt=stt, profiles=profiles), resolved
