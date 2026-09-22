"""Reconhecimento de quem está falando (ECAPA-TDNN, via SpeechBrain).

Cada pessoa autorizada tem um arquivo `voices/<nome>.npy` com a média dos
embeddings das frases que ela gravou. Na hora do comando, o áudio vira um
embedding e é comparado com cada perfil por similaridade de cosseno.

AVISO: isto é um FILTRO, não segurança. Uma gravação da sua voz tocada num
alto-falante passa. Comandos destrutivos devem usar `confirm:` no YAML.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .audio import normalize_peak
from .config import MODELS_DIR, VOICES_DIR, SpeakerSettings

log = logging.getLogger(__name__)

ECAPA_SOURCE = "speechbrain/spkrec-ecapa-voxceleb"
# Abaixo disso o embedding fica instável demais para confiar no resultado.
_SHORT_AUDIO_S = 1.0


@dataclass
class Identification:
    name: str | None
    score: float
    authorized: bool


class SpeakerVerifier:
    def __init__(self, settings: SpeakerSettings, voices_dir: Path = VOICES_DIR) -> None:
        self.settings = settings
        self.voices_dir = voices_dir
        self.profiles: dict[str, np.ndarray] = {}
        self._encoder = None

    # -- modelo --------------------------------------------------------

    def _ensure_encoder(self):  # noqa: ANN202
        if self._encoder is not None:
            return self._encoder

        from speechbrain.inference.speaker import EncoderClassifier

        kwargs: dict[str, object] = {}
        try:
            # No Windows o SpeechBrain tenta criar symlinks e quebra sem o
            # Modo de Desenvolvedor ligado. COPY evita isso.
            from speechbrain.utils.fetching import LocalStrategy

            kwargs["local_strategy"] = LocalStrategy.COPY
        except ImportError:  # pragma: no cover - versões antigas
            log.debug("LocalStrategy indisponível nesta versão do SpeechBrain.")

        log.info("Carregando o modelo de voz ECAPA...")
        self._encoder = EncoderClassifier.from_hparams(
            source=ECAPA_SOURCE,
            savedir=str(MODELS_DIR / "ecapa"),
            run_opts={"device": "cpu"},
            **kwargs,
        )
        log.info("Modelo de voz pronto.")
        return self._encoder

    def embed(self, audio: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
        """Converte um trecho de fala num vetor unitário (a 'impressão vocal')."""
        import torch

        duration = len(audio) / sample_rate
        if duration < _SHORT_AUDIO_S:
            log.debug("Áudio curto (%.2fs) — identificação menos confiável.", duration)

        encoder = self._ensure_encoder()
        # Nivelar aqui também: senão a impressão vocal muda conforme a distância
        # do microfone, e o cadastro deixa de bater com o uso do dia a dia.
        audio = normalize_peak(audio)
        wav = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32)).unsqueeze(0)
        with torch.no_grad():
            embedding = encoder.encode_batch(wav).squeeze().cpu().numpy()

        norm = np.linalg.norm(embedding)
        if norm == 0:
            raise ValueError("Embedding vazio — o áudio provavelmente é silêncio.")
        return embedding / norm

    # -- perfis --------------------------------------------------------

    def load_profiles(self) -> int:
        """Carrega os perfis de voz do disco. Retorna quantos foram carregados."""
        self.profiles.clear()
        if not self.voices_dir.exists():
            return 0
        for path in sorted(self.voices_dir.glob("*.npy")):
            try:
                vector = np.load(path)
                norm = np.linalg.norm(vector)
                if norm == 0:
                    raise ValueError("vetor nulo")
                self.profiles[path.stem] = vector / norm
            except Exception as exc:  # noqa: BLE001
                log.error("Perfil de voz inválido em %s: %s", path.name, exc)
        if self.profiles:
            log.info("Vozes autorizadas: %s", ", ".join(sorted(self.profiles)))
        return len(self.profiles)

    def save_profile(self, name: str, embeddings: list[np.ndarray], self_test: float | None = None) -> Path:
        """Salva a média dos embeddings como o perfil de `name`."""
        if not embeddings:
            raise ValueError("Nenhuma gravação para criar o perfil.")
        mean = np.mean(np.stack(embeddings), axis=0)
        mean = mean / np.linalg.norm(mean)

        self.voices_dir.mkdir(parents=True, exist_ok=True)
        path = self.voices_dir / f"{name}.npy"
        np.save(path, mean)

        meta = {
            "name": name,
            "samples": len(embeddings),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "model": ECAPA_SOURCE,
            "self_test_score": self_test,
        }
        (self.voices_dir / f"{name}.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return path

    # -- verificação ---------------------------------------------------

    def identify(self, audio: np.ndarray) -> Identification:
        """Diz quem falou e se a pessoa está autorizada."""
        if not self.settings.enabled:
            return Identification(name=None, score=1.0, authorized=True)

        if not self.profiles:
            # Sem ninguém cadastrado, travar tudo deixaria o assistente inútil.
            log.warning(
                "Trava de voz ligada mas nenhum perfil cadastrado — liberando. "
                "Rode 'python tools/enroll.py --name <seu-nome>'."
            )
            return Identification(name=None, score=0.0, authorized=True)

        try:
            embedding = self.embed(audio)
        except Exception as exc:  # noqa: BLE001
            log.error("Falha ao identificar a voz: %s", exc)
            return Identification(name=None, score=0.0, authorized=self.settings.mode == "warn")

        name, score = max(
            ((n, float(np.dot(embedding, p))) for n, p in self.profiles.items()),
            key=lambda item: item[1],
        )
        passed = score >= self.settings.threshold

        if passed:
            log.info("Voz reconhecida: %s (%.3f)", name, score)
            return Identification(name=name, score=score, authorized=True)

        if self.settings.mode == "warn":
            log.warning(
                "Voz NÃO reconhecida (melhor: %s = %.3f, limite %.3f) — liberado por estar em modo 'warn'.",
                name,
                score,
                self.settings.threshold,
            )
            return Identification(name=None, score=score, authorized=True)

        log.warning(
            "Voz recusada (melhor: %s = %.3f, limite %.3f).", name, score, self.settings.threshold
        )
        return Identification(name=None, score=score, authorized=False)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    """Similaridade de cosseno entre dois embeddings já normalizados."""
    return float(np.dot(a, b))
