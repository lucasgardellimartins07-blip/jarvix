"""Carrega e valida config/settings.yaml e config/commands.yaml.

Toda a configuração fica em YAML de propósito: adicionar um comando novo
não deve exigir mexer em Python.
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
VOICES_DIR = ROOT / "voices"
LOGS_DIR = ROOT / "logs"
MODELS_DIR = ROOT / "models"
SCRIPTS_DIR = ROOT / "scripts"

SETTINGS_PATH = CONFIG_DIR / "settings.yaml"
LOCAL_SETTINGS_PATH = CONFIG_DIR / "settings.local.yaml"
COMMANDS_PATH = CONFIG_DIR / "commands.yaml"

log = logging.getLogger(__name__)

T = TypeVar("T")


class ConfigError(Exception):
    """Erro de configuração com mensagem legível para o usuário."""


@dataclass
class AudioSettings:
    # Número do dispositivo, um pedaço do nome dele, ou None (padrão do Windows).
    # O nome é mais confiável: os índices mudam quando você pluga/desconecta áudio.
    input_device: int | str | None = None
    # Qual canal da entrada carrega o microfone. Mic de headset em entrada
    # estéreo às vezes manda sinal só no canal 1. Descubra com mic_diagnose.py.
    input_channel: int = 0
    # "auto" ajusta o ganho sozinho; ou um número fixo (ex: 8.0) para travar.
    gain: float | str = "auto"
    sample_rate: int = 16000
    # O Silero VAD v5 só aceita blocos de 512 amostras a 16 kHz. Não mexa.
    block_size: int = 512
    vad_threshold: float = 0.5
    silence_ms: int = 700
    min_speech_ms: int = 300
    max_speech_ms: int = 12000
    pre_roll_ms: int = 320


@dataclass
class SttSettings:
    wake_model: str = "small"
    command_model: str = "small"
    compute_type: str = "int8"
    language: str = "pt"
    beam_size: int = 1
    # Palavras raras que o Whisper não conhece. Avisar sobre "Jarvix" é o que
    # faz a palavra de ativação ser reconhecida de forma confiável.
    hotwords: str | None = "Jarvix"
    # Confiança mínima do trecho. Muito perto de zero descarta fala legítima:
    # frases curtas em português rotineiramente ficam entre -1.0 e -1.5.
    min_avg_logprob: float = -2.0


@dataclass
class WakeSettings:
    word: str = "Jarvix"
    variants: list[str] = field(
        default_factory=lambda: ["jarvix", "jarvis", "jarves", "jarvez", "jarvic"]
    )
    threshold: int = 82
    reply: str = "Pois não?"
    beep: bool = True
    command_timeout_s: float = 8.0
    # Permite falar tudo de uma vez: "Jarvix, ativar modo trabalho"
    allow_inline_command: bool = True


@dataclass
class TtsSettings:
    engine: str = "edge"  # edge | sapi
    voice: str = "pt-BR-AntonioNeural"
    rate: str = "+0%"
    volume: str = "+0%"
    sapi_voice: str = "Maria"


@dataclass
class SpeakerSettings:
    enabled: bool = True
    mode: str = "strict"  # strict = bloqueia | warn = só registra no log
    threshold: float = 0.35
    deny_reply: str = "Desculpe, não reconheci sua voz."


@dataclass
class BehaviorSettings:
    unknown_reply: str = "Não entendi o comando."
    intent_threshold: int = 78
    log_level: str = "INFO"
    confirm_yes: list[str] = field(
        default_factory=lambda: ["sim", "isso", "confirma", "confirmar", "pode", "claro", "aham"]
    )
    confirm_no: list[str] = field(
        default_factory=lambda: ["não", "nao", "cancela", "cancelar", "esquece", "para"]
    )


@dataclass
class Settings:
    audio: AudioSettings = field(default_factory=AudioSettings)
    stt: SttSettings = field(default_factory=SttSettings)
    wake: WakeSettings = field(default_factory=WakeSettings)
    tts: TtsSettings = field(default_factory=TtsSettings)
    speaker: SpeakerSettings = field(default_factory=SpeakerSettings)
    behavior: BehaviorSettings = field(default_factory=BehaviorSettings)


@dataclass
class Command:
    id: str
    phrases: list[str]
    actions: list[dict[str, Any]]
    reply: str | None = None
    require_auth: bool = False
    confirm: str | None = None
    enabled: bool = True


def _build(cls: type[T], data: Any, where: str) -> T:
    """Constrói uma dataclass a partir de um dict, avisando sobre chaves desconhecidas."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"'{where}' deveria ser um bloco de chave/valor, veio {type(data).__name__}.")
    known = {f.name for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
    for key in set(data) - known:
        log.warning("settings.yaml: chave desconhecida '%s.%s' ignorada.", where, key)
    return cls(**{k: v for k, v in data.items() if k in known})  # type: ignore[call-arg]


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML inválido em {path.name}: {exc}") from exc
    return data or {}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_settings(path: Path = SETTINGS_PATH) -> Settings:
    """Lê settings.yaml e, se existir, sobrepõe com settings.local.yaml."""
    data = _read_yaml(path)
    if LOCAL_SETTINGS_PATH.exists():
        data = _deep_merge(data, _read_yaml(LOCAL_SETTINGS_PATH))
        log.info("Sobreposições de settings.local.yaml aplicadas.")

    settings = Settings(
        audio=_build(AudioSettings, data.get("audio"), "audio"),
        stt=_build(SttSettings, data.get("stt"), "stt"),
        wake=_build(WakeSettings, data.get("wake"), "wake"),
        tts=_build(TtsSettings, data.get("tts"), "tts"),
        speaker=_build(SpeakerSettings, data.get("speaker"), "speaker"),
        behavior=_build(BehaviorSettings, data.get("behavior"), "behavior"),
    )

    if settings.audio.block_size != 512:
        log.warning("audio.block_size forçado para 512 (exigência do Silero VAD).")
        settings.audio.block_size = 512
    if settings.speaker.mode not in ("strict", "warn"):
        raise ConfigError(f"speaker.mode deve ser 'strict' ou 'warn', veio '{settings.speaker.mode}'.")
    if settings.tts.engine not in ("edge", "sapi"):
        raise ConfigError(f"tts.engine deve ser 'edge' ou 'sapi', veio '{settings.tts.engine}'.")
    return settings


def load_commands(path: Path = COMMANDS_PATH) -> list[Command]:
    """Lê commands.yaml. Levanta ConfigError com mensagem útil se algo estiver errado."""
    data = _read_yaml(path)
    raw = data.get("commands")
    if not raw:
        raise ConfigError(f"{path.name} não tem nenhum comando na lista 'commands'.")
    if not isinstance(raw, list):
        raise ConfigError(f"{path.name}: 'commands' precisa ser uma lista.")

    commands: list[Command] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        where = f"commands[{index}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{where} deveria ser um bloco de chave/valor.")

        cmd_id = item.get("id")
        if not cmd_id:
            raise ConfigError(f"{where} está sem 'id'.")
        if cmd_id in seen:
            raise ConfigError(f"Comando com 'id' duplicado: '{cmd_id}'.")
        seen.add(cmd_id)

        phrases = item.get("phrases") or []
        if not isinstance(phrases, list) or not phrases:
            raise ConfigError(f"Comando '{cmd_id}' precisa de ao menos uma frase em 'phrases'.")

        actions = item.get("actions") or []
        if not isinstance(actions, list):
            raise ConfigError(f"Comando '{cmd_id}': 'actions' precisa ser uma lista.")
        for action_index, action in enumerate(actions):
            if not isinstance(action, dict) or "type" not in action:
                raise ConfigError(
                    f"Comando '{cmd_id}', ação {action_index}: falta a chave 'type'."
                )

        commands.append(
            Command(
                id=str(cmd_id),
                phrases=[str(p) for p in phrases],
                actions=actions,
                reply=item.get("reply"),
                require_auth=bool(item.get("require_auth", False)),
                confirm=item.get("confirm"),
                enabled=bool(item.get("enabled", True)),
            )
        )

    enabled = [c for c in commands if c.enabled]
    if not enabled:
        raise ConfigError(f"{path.name}: todos os comandos estão com 'enabled: false'.")
    return enabled
