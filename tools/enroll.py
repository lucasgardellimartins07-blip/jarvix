"""Cadastra uma voz autorizada.

    python tools/enroll.py --name lucas      # grava e cria o perfil
    python tools/enroll.py --list            # mostra quem já está cadastrado
    python tools/enroll.py --delete fulano   # remove um perfil

O perfil fica em voices/<nome>.npy: é a média das "impressões vocais" das
frases gravadas. Comandos com `require_auth: true` só rodam para quem estiver
cadastrado aqui.

Lembre: isto é um filtro, não segurança. Uma gravação da sua voz passa.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.audio import resolve_input_device  # noqa: E402
from jarvix.config import VOICES_DIR, load_settings  # noqa: E402
from jarvix.speaker import SpeakerVerifier, cosine  # noqa: E402

PHRASES = [
    "Jarvix, ativar modo trabalho.",
    "Que horas são agora, por favor?",
    "Abra o navegador e o editor de código.",
    "O rato roeu a roupa do rei de Roma.",
    "Hoje o dia está bom para programar bastante.",
    "Jarvix, desligar o computador agora.",
    "Preciso subir o Apache e o banco de dados.",
    "Coloca uma música e aumenta o volume.",
]

SAMPLE_RATE = 16000
# Abaixo disso o que foi gravado é praticamente silêncio.
#
# O valor precisa ser generoso: microfone de headset entrega fala com RMS
# na casa de 0.006, enquanto silêncio de verdade fica em 0.00002 — três
# ordens de grandeza abaixo. Um limite apertado aqui rejeitaria gravações
# boas e faria o cadastro pedir repetição sem motivo. O nível em si não
# importa para a identificação: o embedding é extraído do áudio já
# normalizado (ver normalize_peak em speaker.embed).
MIN_RMS = 0.001
NAME_RE = re.compile(r"^[a-z0-9_-]+$")


def record(seconds: float, device: int | None, channel: int = 0) -> np.ndarray:
    audio = sd.rec(
        int(seconds * SAMPLE_RATE),
        samplerate=SAMPLE_RATE,
        channels=channel + 1,
        dtype="float32",
        device=device,
    )
    sd.wait()
    return audio[:, channel].copy()


_LINHA = " " * 40


def countdown(seconds: int = 3) -> None:
    for value in range(seconds, 0, -1):
        print(f"  {value}...".ljust(len(_LINHA)), end="\r", flush=True)
        time.sleep(1)
    print("  GRAVANDO — fale agora!".ljust(len(_LINHA)), end="\r", flush=True)


def limpar_linha() -> None:
    """Apaga o contador antes de escrever por cima dele."""
    print(_LINHA, end="\r", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Cadastra uma voz autorizada.")
    parser.add_argument("--name", help="Nome do perfil (só letras minúsculas, números, - e _).")
    parser.add_argument("--samples", type=int, default=6, help="Quantas frases gravar (padrão: 6).")
    parser.add_argument("--seconds", type=float, default=4.0, help="Duração de cada gravação.")
    parser.add_argument("--device", type=int, default=None, help="Índice do microfone.")
    parser.add_argument("--list", action="store_true", help="Lista os perfis cadastrados.")
    parser.add_argument("--delete", metavar="NOME", help="Apaga um perfil.")
    args = parser.parse_args()

    settings = load_settings()

    if args.list:
        profiles = sorted(VOICES_DIR.glob("*.npy")) if VOICES_DIR.exists() else []
        if not profiles:
            print("Nenhuma voz cadastrada ainda.")
        else:
            print("Vozes autorizadas:\n")
            for path in profiles:
                print(f"  {path.stem}")
        return 0

    if args.delete:
        removed = False
        for suffix in (".npy", ".json"):
            path = VOICES_DIR / f"{args.delete}{suffix}"
            if path.exists():
                path.unlink()
                removed = True
        print(f"Perfil '{args.delete}' removido." if removed else f"Não achei o perfil '{args.delete}'.")
        return 0 if removed else 1

    if not args.name:
        parser.error("informe --name (ou use --list / --delete)")

    name = args.name.strip().lower()
    if not NAME_RE.match(name):
        parser.error("o nome só pode ter letras minúsculas, números, '-' e '_'")

    if args.samples < 3:
        parser.error("grave pelo menos 3 frases para o perfil ficar estável")

    canal = max(0, settings.audio.input_channel)
    device = resolve_input_device(
        args.device if args.device is not None else settings.audio.input_device,
        SAMPLE_RATE,
        canal + 1,
    )
    existing = VOICES_DIR / f"{name}.npy"
    if existing.exists():
        answer = input(f"O perfil '{name}' já existe. Substituir? [s/N] ").strip().lower()
        if answer not in ("s", "sim", "y", "yes"):
            print("Cancelado.")
            return 0

    print(f"\nCadastrando a voz de '{name}'.")
    print(f"Vou gravar {args.samples} frases de {args.seconds:.0f} segundos cada.")
    print("Fale no tom normal, na distância que você usa no dia a dia.\n")

    verifier = SpeakerVerifier(settings.speaker)
    embeddings: list[np.ndarray] = []
    index = 0
    while len(embeddings) < args.samples:
        phrase = PHRASES[index % len(PHRASES)]
        index += 1
        print(f"[{len(embeddings) + 1}/{args.samples}] Diga: \"{phrase}\"")
        input("  Enter quando estiver pronto...")
        countdown()

        audio = record(args.seconds, device, canal)
        limpar_linha()
        rms = float(np.sqrt(np.mean(audio**2)))
        if rms < MIN_RMS:
            print(f"  Quase não ouvi nada (nível {rms:.4f}). Vamos repetir.\n")
            print("  Se isso repetir, confira o mute físico do headset.\n")
            continue

        try:
            embeddings.append(verifier.embed(audio))
        except Exception as exc:  # noqa: BLE001
            print(f"  Falhei ao processar: {exc}. Vamos repetir.\n")
            continue
        print(f"  Ok (nível {rms:.3f}).\n")

    # Teste honesto: monta um perfil sem a última gravação e testa com ela.
    held_out = embeddings[-1]
    trial = np.mean(np.stack(embeddings[:-1]), axis=0)
    trial = trial / np.linalg.norm(trial)
    self_test = cosine(trial, held_out)

    path = verifier.save_profile(name, embeddings, self_test=self_test)

    suggested = max(0.20, min(0.60, round(self_test - 0.12, 2)))
    print("-" * 62)
    print(f"Perfil salvo em {path}")
    print(f"Teste com uma gravação que ficou de fora: {self_test:.3f}")
    print(f"\nSugestão para o config/settings.yaml:\n")
    print("  speaker:")
    print(f"    threshold: {suggested}")
    print("    mode: strict")
    print("\nDica: deixe 'mode: warn' por alguns dias primeiro. Ele libera tudo,")
    print("mas registra o score de cada comando em logs/jarvix.log — aí você vê")
    print("na prática qual limite separa você dos outros antes de travar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
