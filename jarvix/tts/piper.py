"""Voz neural OFFLINE com o Piper (ONNX na CPU).

A voz (.onnx + .onnx.json, ~63 MB) fica em models/piper/ e é carregada uma
vez. Nada é baixado em tempo de execução: se a voz faltar, PiperTTS levanta
TtsError dizendo como prepará-la (tools/warmup.py --piper-voice NOME).

Toca o WAV com o winsound (o player nativo do Windows), e não pelo PortAudio:
o microfone usa o PortAudio na thread principal e pode reiniciá-lo ao trocar
de dispositivo, o que cortaria a fala no meio.

Licença: o pacote piper-tts 1.8 (OHF-Voice/piper1-gpl) é GPL-3.0-or-later, por
embutir o espeak-ng. Cada voz tem a própria licença; veja o MODEL_CARD salvo
ao lado do .onnx pelo warmup.
"""

from __future__ import annotations

import logging
import tempfile
import threading
import uuid
import wave
from pathlib import Path

from ..config import MODELS_DIR, TtsSettings
from .base import TtsError

log = logging.getLogger(__name__)

PIPER_DIR = MODELS_DIR / "piper"

# Vozes pt-BR publicadas em rhasspy/piper-voices (conferidas em 24/11/2026).
PT_BR_VOICES = ("pt_BR-faber-medium", "pt_BR-cadu-medium", "pt_BR-jeff-medium", "pt_BR-edresson-low")


def _short_path(path: Path) -> str | None:
    """Nome curto 8.3 do Windows (só ASCII), ou None se não houver."""
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 1024) and buf.value.isascii():
            return buf.value
    except Exception:  # noqa: BLE001
        pass
    return None


def espeak_data_dir() -> Path:
    """Pasta de dados do espeak-ng com caminho só em ASCII.

    O espeak-ng (embutido no piper-tts) não abre pastas com acento no Windows e,
    pior, ENCERRA o processo inteiro quando não acha os dados (medido: Jarvix
    em "C:\\DEV\\Jarvix Instalação Teste" fechava sozinho ao carregar a voz).
    Ordem: a pasta original, se já for ASCII; o nome curto 8.3 dela; uma cópia
    em C:\\ProgramData\\Jarvix (feita uma vez).
    """
    from piper.phonemize_espeak import ESPEAK_DATA_DIR

    original = Path(ESPEAK_DATA_DIR)
    if str(original).isascii():
        return original
    short = _short_path(original)
    if short and Path(short).exists():
        return Path(short)
    import os
    import shutil

    base = Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "Jarvix" / "espeak-ng-data"
    if not str(base).isascii():
        raise TtsError(f"Não há caminho só com ASCII para os dados do espeak-ng ({original}).")
    marker = base / ".copiado_de"
    if not (marker.exists() and marker.read_text(encoding="utf-8") == str(original)):
        if base.exists():
            shutil.rmtree(base, ignore_errors=True)
        shutil.copytree(original, base)
        marker.write_text(str(original), encoding="utf-8")
        log.info("Dados do espeak-ng copiados para %s (a pasta do Jarvix tem acento).", base)
    return base


def voice_files(name: str, folder: Path = PIPER_DIR) -> tuple[Path, Path]:
    return folder / f"{name}.onnx", folder / f"{name}.onnx.json"


def installed_voices(folder: Path = PIPER_DIR) -> list[str]:
    return sorted(p.name[: -len(".onnx")] for p in folder.glob("*.onnx") if Path(f"{p}.json").exists())


class PiperTTS:
    name = "piper"

    def __init__(self, settings: TtsSettings, folder: Path = PIPER_DIR) -> None:
        model, config = voice_files(settings.piper_voice, folder)
        if not model.exists() or not config.exists():
            raise TtsError(
                f"Voz Piper '{settings.piper_voice}' não está em {folder}. O Jarvix não baixa nada "
                "sozinho. Prepare-a uma vez, com internet:  .venv\\Scripts\\python tools\\warmup.py "
                f"--piper-voice {settings.piper_voice}"
            )
        try:
            from piper import PiperVoice, SynthesisConfig
        except ImportError as exc:
            raise TtsError("Pacote piper-tts não instalado (pip install piper-tts).") from exc

        self.voice_name = settings.piper_voice
        self._voice = PiperVoice.load(model, config_path=config, espeak_data_dir=espeak_data_dir())
        speed = float(settings.piper_speed or 1.0)
        self._config = SynthesisConfig(length_scale=1.0 / max(0.5, min(speed, 2.0)))
        self._temp_dir = Path(tempfile.gettempdir()) / "jarvix-tts"
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        log.info("Voz Piper '%s' carregada.", self.voice_name)

    def synthesize_to(self, text: str, path: Path) -> None:
        """Gera o WAV sem tocar (usado pelas amostras e pela validação offline)."""
        with self._lock, wave.open(str(path), "wb") as wav:
            self._voice.synthesize_wav(text, wav, syn_config=self._config)

    def say(self, text: str) -> None:
        if not text.strip():
            return
        import winsound

        path = self._temp_dir / f"{uuid.uuid4().hex}.wav"
        try:
            try:
                self.synthesize_to(text, path)
            except Exception as exc:
                raise TtsError(f"Piper falhou (voz '{self.voice_name}'): {exc}") from exc
            if not path.exists() or path.stat().st_size <= 44:
                raise TtsError("Piper devolveu um áudio vazio.")
            winsound.PlaySound(str(path), winsound.SND_FILENAME)
        finally:
            path.unlink(missing_ok=True)
