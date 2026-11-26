"""Carrega e valida config/settings.yaml e config/commands.yaml.

Toda a configuração fica em YAML de propósito: adicionar um comando novo
não deve exigir mexer em Python.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import yaml

# --- onde fica cada coisa ----------------------------------------------------
#
# ROOT = o código (pasta "app" da instalação, ou o repositório no desenvolvimento).
# Instalado pelo Jarvix-Setup (marca INSTALLED_MARKER ao lado do código), o
# programa pode estar numa pasta só de leitura, então tudo que muda vai para os
# dados do usuário (%LOCALAPPDATA%\Jarvix), que o desinstalador preserva:
#
#   instalação  {app}\Jarvix.exe, {app}\runtime\ (Python), {app}\app\ (= ROOT),
#               {app}\models\ (modelos que vêm no instalador)
#   usuário     %LOCALAPPDATA%\Jarvix\config (settings.local.yaml, commands.yaml),
#               logs, voices, cache (calibração, municípios), browser_profile, bench
#
# No desenvolvimento (sem a marca) tudo continua dentro do repositório.
# JARVIX_DATA e JARVIX_MODELS sobrepõem os dois (testes de instalação).
ROOT = Path(__file__).resolve().parent.parent
INSTALLED_MARKER = ROOT / "instalacao.json"
INSTALLED = INSTALLED_MARKER.exists()


def _default_data_dir() -> Path:
    if not INSTALLED:
        return ROOT
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Jarvix"


DATA_DIR = Path(os.environ.get("JARVIX_DATA") or _default_data_dir())
MODELS_DIR = Path(os.environ.get("JARVIX_MODELS") or (ROOT.parent / "models" if INSTALLED else ROOT / "models"))
CACHE_DIR = DATA_DIR / "cache" if INSTALLED or os.environ.get("JARVIX_DATA") else MODELS_DIR
DEFAULT_CONFIG_DIR = ROOT / "config"
CONFIG_DIR = DATA_DIR / "config"
VOICES_DIR = DATA_DIR / "voices"
LOGS_DIR = DATA_DIR / "logs"
SCRIPTS_DIR = ROOT / "scripts"

SETTINGS_PATH = DEFAULT_CONFIG_DIR / "settings.yaml"
LOCAL_SETTINGS_PATH = CONFIG_DIR / "settings.local.yaml"
DEFAULT_COMMANDS_PATH = DEFAULT_CONFIG_DIR / "commands.yaml"
COMMANDS_PATH = CONFIG_DIR / "commands.yaml"
LOCAL_COMMANDS_PATH = CONFIG_DIR / "commands.local.yaml"


def user_commands_path() -> Path:
    """commands.yaml do usuário. Instalado, a 1ª execução copia o padrão para
    os dados do usuário: ele edita lá, e uma atualização não sobrescreve.

    Um commands.local.yaml ao lado (fora do git) tem prioridade: é onde ficam
    comandos com caminhos e projetos desta máquina."""
    if LOCAL_COMMANDS_PATH.exists():
        return LOCAL_COMMANDS_PATH
    if COMMANDS_PATH.exists() or COMMANDS_PATH == DEFAULT_COMMANDS_PATH:
        return COMMANDS_PATH
    try:
        COMMANDS_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEFAULT_COMMANDS_PATH, COMMANDS_PATH)
        return COMMANDS_PATH
    except OSError:
        return DEFAULT_COMMANDS_PATH


def app_version() -> str:
    """Versão do programa (version.json ao lado do código)."""
    try:
        import json

        return str(json.loads((ROOT / "version.json").read_text(encoding="utf-8"))["versao"])
    except (OSError, ValueError, KeyError):
        from . import __version__

        return f"{__version__} (dev)"

log = logging.getLogger(__name__)

T = TypeVar("T")


class ConfigError(Exception):
    """Erro de configuração com mensagem legível para o usuário."""


@dataclass
class AudioSettings:
    # Qual canal da entrada carrega o microfone. Mic de headset em entrada
    # estéreo às vezes manda sinal só no canal 1. Descubra com mic_diagnose.py.
    input_channel: int = 0
    # "auto" ajusta o ganho sozinho; ou um número fixo (ex: 8.0) para travar.
    gain: float | str = "auto"
    # Teto do ganho automático. Medido nas gravações reais (bench/dataset):
    # com 30 o ganho sobe no silêncio e a 1ª sílaba satura; ver README.
    max_gain: float = 30.0
    sample_rate: int = 16000
    # O Silero VAD v5 só aceita blocos de 512 amostras a 16 kHz. Não mexa.
    block_size: int = 512
    vad_threshold: float = 0.5
    silence_ms: int = 700
    min_speech_ms: int = 300
    max_speech_ms: int = 12000
    pre_roll_ms: int = 320
    # Corte forçado (max_speech_ms) procura a pausa mais longa nestes últimos
    # ms e corta nela, levando o resto para o próximo trecho. 0 = corta
    # exatamente no limite (comportamento antigo, pode partir uma palavra).
    cut_search_ms: int = 0


@dataclass
class SttSettings:
    # Perfil de desempenho (jarvix/performance.py): auto | economico |
    # equilibrado | alta_precisao | manual. Fora do "manual", ele escolhe
    # motor, modelo, quantização e beam (comandos e ditado) pelo hardware.
    performance: str = "manual"
    # Motor de reconhecimento. Só existe o whispercpp (o faster-whisper foi
    # removido em 25/11/2026; ver README).
    backend: str = "whispercpp"
    wake_model: str = "small"
    command_model: str = "small"
    language: str = "pt"
    beam_size: int = 1
    # Palavras raras extras para o prompt do Whisper (nomes próprios seus).
    # A palavra de ativação entra sozinha (activation.whisper_prompt); depois de
    # load_settings() este campo já contém as duas coisas.
    hotwords: str | None = None
    # Confiança mínima do trecho. Muito perto de zero descarta fala legítima:
    # frases curtas em português rotineiramente ficam entre -1.0 e -1.5.
    min_avg_logprob: float = -2.0
    # auto | cpu | gpu | vulkan | cuda. "auto" (whispercpp) só usa a GPU se
    # ela couber na VRAM e for medida mais rápida que a CPU. Qualquer falha de
    # GPU volta para a CPU e fica registrada no log.
    device: str = "auto"
    # Threads de CPU. 0 = automático (threads lógicas, até 12).
    cpu_threads: int = 0
    # --- só whispercpp ---
    # Quantização do arquivo ggml: "" (f16), q8_0, q5_1, q5_0, q4_0...
    quant: str = ""
    # GPU específica (0 = a primeira que o ggml lista); -1 = escolhe sozinho.
    gpu_device: int = -1
    # Contexto do encoder: 0 = janela inteira (30 s); -1 = proporcional à fala.
    audio_ctx: int = 0
    flash_attn: bool = True
    # Texto de contexto opcional para o Whisper (vocabulário, estilo). None = sem.
    initial_prompt: str | None = None
    # Perda silenciosa: o Whisper às vezes descarta a janela INTEIRA
    # como "sem fala" num trecho em que o VAD achou fala (medido: 28 s de
    # ditado sumiram). Um trecho com pelo menos empty_retry_min_s que volta
    # sem nenhum segmento é sempre avisado no log; com empty_retry_lead_ms > 0
    # ele é retranscrito uma vez com esse silêncio antes (recuperou o caso
    # medido). 0 = sem retentativa. Os filtros de silêncio continuam valendo.
    empty_retry_min_s: float = 5.0
    empty_retry_lead_ms: int = 0


@dataclass
class AssistantSettings:
    # Nome do software (janelas, bandeja, logs). NÃO é a palavra de ativação.
    name: str = "Jarvix"


@dataclass
class ActivationSettings:
    """Palavra que acorda o assistente (jarvix/wakeword.py)."""

    word: str = "Atlas"
    # Outras formas aceitas (ex.: grafias que o Whisper costuma usar para a
    # sua palavra). Opcional; nada é aceito automaticamente além da palavra.
    aliases: list[str] = field(default_factory=list)
    case_sensitive: bool = False
    normalize_accents: bool = True
    # False = só a palavra/alias exato (recomendado). True = aproximado, com
    # nota mínima fuzzy_threshold (0-100); mais ativações e mais disparos falsos.
    fuzzy_matching: bool = False
    fuzzy_threshold: int = 88
    # A palavra tem de estar entre as primeiras N+1 palavras da fala (sem contar
    # "ei", "oi", "bom dia"...). -1 = qualquer posição.
    max_position: int = 1
    # Pôr a palavra no prompt inicial do Whisper (melhora a grafia de nomes).
    whisper_prompt: bool = True


@dataclass
class WakeSettings:
    """Comportamento depois de acordar. A palavra em si fica em `activation:`."""

    reply: str = "Pois não?"
    beep: bool = True
    command_timeout_s: float = 8.0
    # Permite falar tudo de uma vez: "Atlas, abre o navegador"
    allow_inline_command: bool = True
    # Legado (settings.yaml antigo): wake.word/variants/threshold viram
    # activation.word/aliases/fuzzy_threshold, com aviso no log.
    word: str | None = None
    variants: list[str] | None = None
    threshold: int | None = None


@dataclass
class TtsSettings:
    # piper = neural e offline | sapi = offline, robótica | edge = ONLINE
    engine: str = "piper"
    voice: str = "pt-BR-AntonioNeural"  # só edge
    rate: str = "+0%"  # só edge
    volume: str = "+0%"  # só edge
    sapi_voice: str = "Maria"
    # Piper: nome da voz em models/piper/ e velocidade (1.0 = normal da voz).
    piper_voice: str = "pt_BR-cadu-medium"
    piper_speed: float = 1.0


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
    # Privacidade: o que ele ouve SEM a palavra de ativação (conversa de quem
    # está perto) não vai em texto para logs/jarvix.log, só "fala ignorada".
    # true = registra o texto (o jarvix_monitor/--debug liga isto sozinho).
    log_ignored_speech: bool = False
    # False (padrão) = a ação começa junto com a fala da resposta; True = a
    # resposta termina antes da ação (comportamento antigo, mais lento).
    reply_before_action: bool = False
    confirm_yes: list[str] = field(
        default_factory=lambda: ["sim", "isso", "confirma", "confirmar", "pode", "claro", "aham"]
    )
    confirm_no: list[str] = field(
        default_factory=lambda: ["não", "nao", "cancela", "cancelar", "esquece", "para"]
    )


@dataclass
class WeatherSettings:
    # Cidade usada quando você não fala uma ("Jarvix, vai chover hoje?").
    default_city: str = "São Paulo"
    timeout_s: float = 8.0


@dataclass
class Settings:
    audio: AudioSettings = field(default_factory=AudioSettings)
    stt: SttSettings = field(default_factory=SttSettings)
    assistant: AssistantSettings = field(default_factory=AssistantSettings)
    activation: ActivationSettings = field(default_factory=ActivationSettings)
    wake: WakeSettings = field(default_factory=WakeSettings)
    tts: TtsSettings = field(default_factory=TtsSettings)
    speaker: SpeakerSettings = field(default_factory=SpeakerSettings)
    behavior: BehaviorSettings = field(default_factory=BehaviorSettings)
    weather: WeatherSettings = field(default_factory=WeatherSettings)
    # Perfis nomeados (seção "profiles:" do settings.yaml): sobreposições de
    # audio/stt aplicadas com apply_profile(). O assistente não usa nenhum
    # por padrão; o tools/transcribe.py --ditado usa o "ditado".
    profiles: dict[str, dict[str, Any]] = field(default_factory=dict)


# Usado se o settings.yaml não tiver "profiles.ditado": são exatamente os
# valores que o tools/transcribe.py --ditado usava fixos no código.
DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "ditado": {"audio": {"silence_ms": 1500, "max_speech_ms": 30000}},
}


def apply_profile(settings: Settings, name: str) -> Settings:
    """Aplica um perfil (ex.: "ditado") sobre audio/stt, sem tocar no arquivo.

    Levanta ConfigError com a lista de perfis se o nome não existir.
    """
    profiles = {**DEFAULT_PROFILES, **settings.profiles}
    if name not in profiles:
        raise ConfigError(f"Perfil '{name}' não existe. Disponíveis: {', '.join(sorted(profiles))}.")
    profile = profiles[name] or {}
    for key in set(profile) - {"audio", "stt"}:
        log.warning("Perfil '%s': seção '%s' ignorada (só audio e stt).", name, key)
    audio = _deep_merge(dataclasses.asdict(settings.audio), profile.get("audio") or {})
    stt = _deep_merge(dataclasses.asdict(settings.stt), profile.get("stt") or {})
    return dataclasses.replace(
        settings,
        audio=_build(AudioSettings, audio, f"profiles.{name}.audio"),
        stt=_build(SttSettings, stt, f"profiles.{name}.stt"),
    )


@dataclass
class Command:
    id: str
    phrases: list[str]
    actions: list[dict[str, Any]]
    reply: str | None = None
    require_auth: bool = False
    confirm: str | None = None
    enabled: bool = True
    # True = a ação só começa depois que o reply terminar de ser falado.
    wait_reply: bool = False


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
        assistant=_build(AssistantSettings, data.get("assistant"), "assistant"),
        activation=_build(ActivationSettings, data.get("activation"), "activation"),
        wake=_build(WakeSettings, data.get("wake"), "wake"),
        tts=_build(TtsSettings, data.get("tts"), "tts"),
        speaker=_build(SpeakerSettings, data.get("speaker"), "speaker"),
        behavior=_build(BehaviorSettings, data.get("behavior"), "behavior"),
        weather=_build(WeatherSettings, data.get("weather"), "weather"),
        profiles=dict(data.get("profiles") or {}),
    )

    _migrate_legacy_wake(settings, has_activation="activation" in data)
    finalize(settings)

    if settings.audio.block_size != 512:
        log.warning("audio.block_size forçado para 512 (exigência do Silero VAD).")
        settings.audio.block_size = 512
    if settings.speaker.mode not in ("strict", "warn"):
        raise ConfigError(f"speaker.mode deve ser 'strict' ou 'warn', veio '{settings.speaker.mode}'.")
    if settings.tts.engine not in ("edge", "sapi", "piper"):
        raise ConfigError(f"tts.engine deve ser 'piper', 'sapi' ou 'edge', veio '{settings.tts.engine}'.")
    return settings


def _migrate_legacy_wake(settings: Settings, has_activation: bool) -> None:
    """settings.yaml antigo (wake.word/variants/threshold) sem a seção activation."""
    wake = settings.wake
    if wake.word is None and wake.variants is None and wake.threshold is None:
        return
    if has_activation:
        log.warning("wake.word/variants/threshold são do formato antigo e foram ignorados: "
                    "a palavra de ativação agora fica em 'activation:'.")
        return
    log.warning("settings.yaml no formato antigo: usando wake.word='%s' como activation.word. "
                "Mova para a seção 'activation:' (ver config/settings.yaml).", wake.word)
    settings.activation = ActivationSettings(
        word=wake.word or ActivationSettings.word,
        aliases=[v for v in (wake.variants or []) if v.lower() != str(wake.word or "").lower()],
        fuzzy_matching=True, fuzzy_threshold=int(wake.threshold or 82), max_position=-1,
    )


def finalize(settings: Settings) -> Settings:
    """Deriva o que depende de outras seções. Chame de novo se mudar activation/stt.

    Hoje: o prompt do Whisper (stt.hotwords) passa a conter a palavra de
    ativação configurada, para todos os motores e perfis.
    """
    from .wakeword import prompt_words

    if not getattr(settings, "_finalized_hotwords", False):
        settings.stt.hotwords = prompt_words(settings)
        object.__setattr__(settings, "_finalized_hotwords", True)
    return settings


def apply_activation(settings: Settings, path: Path) -> Settings:
    """Troca a seção activation por outra (arquivo YAML com 'activation:').

    Usado pelos benchmarks para avaliar gravações feitas com outra palavra (ex.:
    o conjunto histórico com "Jarvix") sem mexer no settings.yaml.
    """
    from .wakeword import prompt_words

    data = _read_yaml(path)
    if "activation" not in data:
        raise ConfigError(f"{path} não tem a seção 'activation:'.")
    activation = _build(ActivationSettings, data["activation"], "activation")
    stt_extra = (data.get("stt") or {}).get("hotwords")
    new = dataclasses.replace(settings, activation=activation,
                              stt=dataclasses.replace(settings.stt, hotwords=stt_extra))
    new.stt.hotwords = prompt_words(new)
    object.__setattr__(new, "_finalized_hotwords", True)
    return new


def load_commands(path: Path | None = None) -> list[Command]:
    """Lê commands.yaml. Levanta ConfigError com mensagem útil se algo estiver errado."""
    path = path or user_commands_path()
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
                wait_reply=bool(item.get("wait_reply", False)),
            )
        )

    enabled = [c for c in commands if c.enabled]
    if not enabled:
        raise ConfigError(f"{path.name}: todos os comandos estão com 'enabled: false'.")
    return enabled
